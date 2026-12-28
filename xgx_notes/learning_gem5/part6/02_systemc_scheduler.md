# 02 · SystemC 进程调度与仿真时间

[Part 6 目录](README.md) · [上一章 · 事件队列](01_event_queue.md) · [下一章 · TLM Bridge](03_tlm_bridge.md)

## 1. SystemC 怎样和 gem5 一起运行？

SystemC 允许用 C++ 描述硬件模块、并发进程和模块之间的通信。以 NPU 为例，寄存器接口可以接收启动命令，计算线程可以等待输入数据，完成后再通过信号通知其他模块。

上一章的 gem5 事件在到期时调用 `process()`。SystemC 线程却可以在 `wait()` 处挂起，稍后从同一位置恢复。**gem5 负责推进仿真时间，SystemC 调度器负责决定哪些进程已经就绪、何时更新信号。** 本章讨论 gem5 内置的 SystemC 内核。

```mermaid
flowchart TB
    K["SystemC_Kernel · 初始化"] -->|setEventQueue| S["SystemC Scheduler"]
    S -->|登记定时通知| T["TimeSlot"]
    S -->|安排就绪进程| R["readyEvent"]
    T --> Q["gem5 EventQueue"]
    R --> Q
    G["CPU、缓存等 gem5 模型"] --> Q
    Q -->|TimeSlot 到期| N["通知等待者，进程进入就绪队列"]
    N -->|需要时安排 readyEvent| S
    Q -->|readyEvent 到期| E["runReady · 执行进程、更新通道、处理通知"]
```

图中有两个不同的队列。gem5 的事件队列按照时间和优先级选择下一个事件。SystemC 调度器内部的就绪队列保存可以运行的方法和线程。把一个线程放进就绪队列后，还要轮到调度器执行它，线程才会继续运行。

## 2. 两边读到的时间为什么相同？

Python 配置中的 [SystemC_Kernel](../../../src/systemc/core/SystemC.py#L35) 对应 C++ 的 `sc_gem5::Kernel`。初始化时，[Kernel](../../../src/systemc/core/kernel.cc#L62) 调用 `scheduler.setEventQueue(eventQueue())`，把自己所属的 gem5 队列交给 [Scheduler](../../../src/systemc/core/scheduler.hh#L240)。调度器用 `eq` 保存这个指针，初始化完成后通过 [eq->schedule()](../../../src/systemc/core/scheduler.hh#L437) 安排 gem5 事件。

SystemC 模型调用 [sc_time_stamp()](../../../src/systemc/core/sc_main.cc#L127) 时，内核从这个队列取得当前 tick。

```cpp
tstamp = sc_time::from_value(::sc_gem5::scheduler.getCurTick());
```

在这一配置中，`sc_time_stamp().value()` 与该队列的 `curTick()` 一致。两者表示的都是时间分辨率单位的计数。若 1 tick = 1 ps，100 ns 就是 100 000 tick。CPU 与 NPU 即使频率不同，也可以用这个基准比较事件的先后。

## 3. TimeSlot 与 readyEvent 怎样配合？

[Scheduler::schedule()](../../../src/systemc/core/scheduler.hh#L253) 根据信号通知或超时的延迟，选择两条路径。

- **非零延迟。** 计算到期 tick，找到对应的 `TimeSlot`。若该时刻还没有时间槽，创建一个并安排到 gem5 队列。多个同一时刻到期的 SystemC 通知可以共享一个时间槽。
- **零延迟通知。** 将通知放入 `deltas`，在当前仿真时刻的通知阶段处理。若需要，调度器会安排 `readyEvent`。这里特指显式指定零延迟的通知，如 `notify(SC_ZERO_TIME)`，与立即通知 `notify()` 有区别。

| gem5 队列里的事件 | 如何接入 gem5 | 执行时做什么 |
|---|---|---|
| [TimeSlot](../../../src/systemc/core/scheduler.hh#L152) | 继承 `gem5::Event` | [process()](../../../src/systemc/core/scheduler.hh#L549) 逐个执行这个时间槽内到期的 SystemC 通知，可能唤醒多个进程 |
| [readyEvent](../../../src/systemc/core/scheduler.hh#L468) | 用 `MemberEventWrapper` 包装 `Scheduler::runReady` | 运行就绪进程、更新通道、处理零延迟通知 |

[TimeSlot](../../../src/systemc/core/scheduler.hh#L155) 使用默认优先级 0，[readyEvent](../../../src/systemc/core/scheduler.cc#L47) 使用 [ReadyPriority](../../../src/systemc/core/scheduler.hh#L429)，数值为 3。因此同一 tick 内，已在队列中的默认优先级事件会先于 `readyEvent` 执行。此时可以先收集多个到期通知，再运行它们唤醒的进程。

[Scheduler::ready()](../../../src/systemc/core/scheduler.cc#L199) 将方法和线程分别加入 `readyListMethods` 和 `readyListThreads`。若当前正在执行求值阶段，调度器可以继续取出新就绪的进程。否则，[scheduleReadyEvent()](../../../src/systemc/core/scheduler.cc#L266) 会检查是否已安排 `readyEvent`，避免为每个被唤醒的进程重复调度。

## 4. 同一时刻为什么能运行多轮？

在 SystemC 中，仿真时间保持不变时，进程之间仍然需要确定更新顺序。一个 delta cycle 包含求值、更新和通知三个阶段。下面用一个初始值为 `false` 的 `sc_signal<bool> done` 说明。

| 阶段 | [Scheduler::runReady()](../../../src/systemc/core/scheduler.cc#L287) 的工作 | 观察到的行为 |
|---|---|---|
| 求值（Evaluate） | 运行就绪进程，直到没有进程可以继续执行 | 进程 A 调用 `done.write(true)`，申请更新 |
| 更新（Update） | `runUpdate()` 调用通道的 `update()` | `done` 的新值生效，产生值变化通知 |
| 通知（Delta notification） | `runDelta()` 处理零延迟通知 | 对该变化敏感的进程 B 就绪 |

下一轮求值时，B 可以读到 `true`。两轮求值可以发生在同一个 tick。**delta cycle 规定同一时刻内部的执行次序，不会额外增加一个时钟周期。**

下图上半部分是共享事件队列，底部放大了一个 tick 内的调度过程。中间的 tick 100、115、130 是[下一章的桥接延迟示例](03_tlm_bridge.md#delay)，单位为 tick，与下节用 ns 表示的线程示例相互独立。

![gem5 与 SystemC 仿真时间同步原理](../../tlm_time_sync.png)

[打开 SVG 矢量图](../../tlm_time_sync.svg)

## 5. 例子：NPU 等待 10 ns 时，缓存还能返回数据吗？

假设 `compute` 已注册为 `SC_THREAD`，初始化时就开始等待 `start_event`。在 100 ns 收到启动通知后，线程用一次定时等待表示计算耗时。示例只处理一次启动。

```cpp
void NPU::compute()
{
    wait(start_event);
    wait(10, SC_NS);
    done.write(true);
}
```

| 仿真时刻 | 发生的操作 | NPU 线程状态 |
|---|---|---|
| 100 ns | 收到启动通知，从 `wait(start_event)` 返回 | 运行 |
| 100 ns | 调用 `wait(10, SC_NS)`，登记 110 ns 到期的通知并让出执行权 | 挂起，等待超时 |
| 105 ns | gem5 处理一笔已安排好的缓存响应 | 仍在等待 |
| 110 ns | `TimeSlot::process()` 触发超时回调 | 就绪 |
| 110 ns | `readyEvent` 驱动 `runReady()`，轮到该线程 | 从 `wait()` 返回，执行 `done.write(true)` |
| 110 ns | 通道更新，随后处理值变化通知 | 本次计算已结束 |

沿源码检查两个关键点。

1. **挂起。** [wait()](../../../src/systemc/core/sc_module.cc#L709) 先调用 [Process::setTimeout()](../../../src/systemc/core/process.cc#L311) 登记超时，再调用 `scheduler.yield()`。因此只有当前线程暂停，105 ns 的缓存响应仍可按时处理。
2. **恢复。** [Process::timeout()](../../../src/systemc/core/process.cc#L318) 调用 `ready()`。线程在同一时刻稍后的求值阶段继续执行。若另一个进程需要读取更新后的 `done`，还要等通道更新和相应通知。

这里的 10 ns 来自设备模型主动调用 `wait()`。下一章讨论另一种延迟来源：当 [TLM Bridge](03_tlm_bridge.md) 收到带时间标注的事务，怎样安排未来的处理动作，同时让调用方立即返回？
