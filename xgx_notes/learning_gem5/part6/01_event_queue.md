# 01 · gem5 事件队列与离散事件仿真

[Part 6 目录](README.md) · [下一章 · SystemC 调度器](02_systemc_scheduler.md)

## 1. 为什么需要事件队列？

CPU 按时钟周期执行，缓存要在访问延迟结束后返回数据，设备也可能在将来某个时刻产生中断。gem5 用**离散事件仿真**把这些动作放在一条时间线上。模型只需说明下一次要做什么、何时做，仿真循环按顺序处理到期的事件。

下面先看单个事件队列。若当前时刻是 tick 100，下一个有效事件在 tick 160，队列可以直接把模拟时间推进到 160。若有多个事件都在 tick 100 到期，仿真循环会在这个时刻先后处理它们。

```mermaid
flowchart TB
    M["CPU、缓存、设备等 SimObject"] -->|通过 EventManager 调用 schedule| Q["EventQueue · 按时间和优先级组织事件"]
    S["simulate"] --> L["doSimLoop"]
    L -->|反复调用| O["EventQueue::serviceOne"]
    O -->|取出队首| Q
    O -->|事件有效| T["setCurTick · 更新队列时间"]
    T --> P["Event::process · 执行回调"]
    P -->|模型可以继续调度| M
```

图中有两条路径。组件通过 `schedule()` 把未来的工作交给队列。仿真循环通过 `serviceOne()` 取出事件，推进时间并执行回调。二者在 `EventQueue` 汇合，调度事件的函数可以先返回，等事件到期再继续工作。

## 2. tick 和时钟周期怎样换算？

`Tick` 是 gem5 表示仿真时刻或时长的整数类型。一个 tick 对应多长时间由仿真时间分辨率决定。周期（cycle）则属于具体的时钟域，同样一段时间可以对应不同的周期数。

假设 **1 tick = 1 ps**，且时钟频率固定。

| 时间间隔 | 时长 | tick 数 |
|---|---:|---:|
| 2 GHz CPU 的 1 周期 | 0.5 ns | 500 |
| 1 GHz 设备的 1 周期 | 1 ns | 1 000 |
| NPU 计算 10 ns | 10 ns | 10 000 |

[Clocked](../../../src/sim/clocked_object.hh#L177) 提供时钟域相关的换算。使用这些接口时，先分清自己要的是**绝对时刻**还是**延迟**。

| 接口 | 返回值 |
|---|---|
| `curTick()` | 当前仿真时刻 |
| `clockPeriod()` | 当前时钟域一个周期的 tick 数 |
| `cyclesToTicks(Cycles(n))` | n 个周期对应的时长 |
| `clockEdge()`、`curCycle()` | 当前或紧接着的下一个时钟边沿的时刻、周期编号 |
| `clockEdge(Cycles(n))` | 从上述边沿再向后数 n 个周期的绝对时刻 |

假设设备的边沿在 tick 0、1000、2000……，当前是 tick 1200。`curTick() + clockPeriod()` 得到 2200，`clockEdge(Cycles(1))` 得到 3000。后一种写法先对齐到 2000，再加一个周期。建模固定时长和等待时钟边沿时，这个区别会影响结果。

## 3. 谁创建事件，谁执行事件？

| 源码入口 | 职责 |
|---|---|
| [Event](../../../src/sim/eventq.hh#L254) | 保存执行时刻、优先级和标志，通过虚函数 `process()` 定义到期动作 |
| [EventFunctionWrapper](../../../src/sim/eventq.hh#L1136) | 继承 Event，把绑定的函数或 lambda 包装成事件 |
| [EventManager](../../../src/sim/eventq.hh#L980) | 持有目标队列的指针，把组件的调度调用转交给队列 |
| [EventQueue](../../../src/sim/eventq.hh#L615) | 管理待处理事件和本队列的当前时刻，取出事件并调用 `process()` |

[SimObject](../../../src/sim/sim_object.hh#L146) 继承了 EventManager。因此设备模型可以写 `schedule(A, 100)`。这里假设 A 是已初始化的事件对象，当前时刻不晚于 tick 100。第二个参数指定**执行时刻**。如果想从现在起再等 100 tick，应写 `schedule(A, curTick() + 100)`。

## 4. 同时到期的事件怎样排序？

假设队列里有 A、B、C、D 四个事件。括号中依次为 **(tick, 优先级)**。tick 和优先级都相同的事件属于同一组，源码称为 *bin*。

```text
head ──► A (100, 0) ──nextBin──► C (100, 50) ──nextBin──► D (160, 0)
         │
         │ nextInBin
         ▼
         B (100, 0)
```

读这张图时，依次看三个条件：

1. **先看 tick。** tick 越小越先处理，所以 A、B、C 都排在 D 前面。
2. **同 tick 看优先级。** 数值越小越先处理，所以 A、B 所在的组排在 C 前面。横向的 `nextBin` 指向下一组的组首。
3. **同 tick、同优先级看入组顺序。** 新事件插在组首，纵向的 `nextInBin` 指向同组的下一个事件。图中是 B 先入、A 后入，所以先取 A、再取 B。如果 A 先入、B 后入，就先取 B、再取 A。

因此，假设处理期间没有事件改变排队情况，图中的取出顺序是 **A → B → C → D**。

这个同组后进先出（LIFO）的规则描述当前实现。若两个操作必须有先后关系，应明确安排依赖或优先级。需要逐行查看链表插入逻辑时，可对照 [Part 2 事件机制](../part2/event_mechanism.md) 和 [insertBefore()](../../../src/sim/eventq.cc#L90)。

## 5. 怎样改变一次已经安排好的事件？

`A.scheduled()` 查询 A 的 `Scheduled` 标志。同一个事件对象不能在已经调度时再次调用 `schedule()`。以下以本队列所属线程操作普通本地事件为例，各行独立阅读。

| 操作 | 调用前 | 调用后的结果 |
|---|---|---|
| [schedule(A, 100)](../../../src/sim/eventq.hh#L757) | A 尚未调度 | A 入队，`scheduled()` 为真 |
| [reschedule(A, 120)](../../../src/sim/eventq.hh#L814) | A 已经调度 | 移除原位置，按 120 重新插入，清除作废标志 |
| [deschedule(A)](../../../src/sim/eventq.hh#L790) | A 已经调度 | 立即移除 A，清除调度与作废标志 |
| [A.squash()](../../../src/sim/eventq.hh#L465) | A 正在队列中等待 | 标记本次事件作废，仍在队列中，`scheduled()` 仍为真 |

`reschedule()` 默认要求事件已调度。传入第三个参数 `always=true` 时，也可以安排一个尚未调度的事件。调度和改期都不能指定过去的时刻。

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Queued: schedule
    Queued --> Queued: reschedule
    Queued --> Idle: deschedule
    Queued --> Squashed: squash
    Squashed --> Queued: reschedule
    Squashed --> Idle: 取出并跳过或立即撤销
    Queued --> Running: 取出并清除 Scheduled
    Running --> Queued: 回调中再次调度
    Running --> Idle: 回调结束且未再调度
```

图中描述可重复使用的事件对象。`Running` 表示回调正在执行，属于执行阶段。此时本次调度标志已清除，回调可以为同一对象安排下一次执行。

## 6. 仿真循环怎样推进时间？

[simulate()](../../../src/sim/simulate.cc#L191) 启动或继续仿真。[doSimLoop()](../../../src/sim/simulate.cc#L293) 反复调用 [serviceOne()](../../../src/sim/eventq.cc#L224)，直到收到退出事件等停止条件。每次调用处理一个队首事件。

1. 取出队首并清除 `Scheduled`。在第 4 节的图里，B 接替 A 成为 `head`，并继承 A 指向 C 的 `nextBin`。
2. 检查 `Squashed`。若事件已作废，清除该标志，跳过本次时间更新和回调。
3. 对有效事件，先用 `setCurTick(event->when())` 更新队列时间，再调用 `event->process()`。因此回调中的 `curTick()` 已经是该事件的执行时刻。

现在让 A 在回调中调度一个新事件 E，执行时刻是 tick 120。下表只列本例中的事件，假设全部有效。

| 回调看到的 tick | 执行事件 | 回调结束后等待的事件 |
|---:|---|---|
| 100 | A | B、C、E、D |
| 100 | B | C、E、D |
| 100 | C | E、D |
| 120 | E | D |
| 160 | D | 无 |

E 在 D 之后加入队列，却先于 D 执行。每次回调都可能改变队列，下一次 `serviceOne()` 读取的是更新后的队首。

## 7. 例子：设备如何每隔五个周期执行一次？

下面是一个 `ClockedObject` 子类的核心逻辑，省略头文件、命名空间和配套的 SimObject 参数定义。假设设备从 tick 0 启动，首个边沿也在 tick 0。

```cpp
class SimpleDevice : public ClockedObject
{
  private:
    EventFunctionWrapper tickEvent;
    void tick();

  public:
    explicit SimpleDevice(const SimpleDeviceParams &p)
        : ClockedObject(p),
          tickEvent([this] { tick(); }, name() + ".tick")
    {}

    void startup() override;
};

void SimpleDevice::startup()
{
    schedule(tickEvent, clockEdge(Cycles(1)));
}

void SimpleDevice::tick()
{
    // 在此更新设备状态。
    schedule(tickEvent, clockEdge(Cycles(5)));
}
```

若设备频率为 1 GHz，首次回调发生在 1 ns，后两次分别在 6 ns、11 ns。每次回调开始时，`tickEvent.scheduled()` 已为假，所以同一个对象可以再次入队。真实模型通常还要判断是否有工作需要继续处理。

仓库中的 [HelloObject](../../../src/learning_gem5/part2/hello_object.cc#L38) 用同样的方式绑定回调，但按固定 tick 间隔再次调度，次数用尽后就停止。对比它的 `curTick() + latency` 和上面的 `clockEdge(Cycles(5))`，可以看出两种计时方式的差别。

<details>
<summary>补充 · 并行仿真中的异步入队</summary>

在并行模式下，如果调度目标是其他事件队列，或者调度时设置了 `global` 参数，事件会先进入目标队列的 `async_queue`。目标队列通过 `handleAsyncInsertions()` 将暂存事件插入有序链表，再按第 4 节的规则取出。

[异步入队条件](../../../src/sim/eventq.hh#L757) · [handleAsyncInsertions()](../../../src/sim/eventq.cc#L458)

</details>

下一章把设备回调换成 [SystemC 调度器](02_systemc_scheduler.md)。当一个线程执行 `wait(10, SC_NS)` 时，gem5 队列里实际增加的是什么事件？
