# gem5 和 SystemC 怎么交互？从一次读请求看 TLM Bridge

本文对应本仓库的 [src/systemc/tlm_bridge](../../../src/systemc/tlm_bridge)。下文用 SC 指 SystemC，用 TLM 指 SystemC 的事务级建模接口。先看 gem5 内置 SystemC 内核下的普通 Timing 读写。

**桥的名字看谁发起请求。一次读请求及其响应只需一座桥。** 如果你的 SC 模型是一个 NPU，CPU 写它的启动寄存器、它再主动读内存，这才是两条独立的请求路径。

![gem5 与 SystemC 双向访存架构](../../tlm_bridge.png)

[打开 SVG 矢量图](../../tlm_bridge.svg)

**XBar（Crossbar，交叉开关）负责把请求送到哪里？** 图中深蓝色的 XBar 是 gem5 里连接 CPU、内存和设备的互连模块。它根据请求的物理地址查找对应的目标端口。多个请求同时争用同一个输出端口时，XBar 还要仲裁，决定谁先通过。

**MMIO（Memory-Mapped I/O，内存映射 I/O）让 CPU 怎么控制设备？** 系统把一段物理地址分配给设备寄存器。CPU 用读写指令访问这些地址，就能读取设备状态或下发命令。假设 NPU 的启动寄存器位于 0x40000000，写入 1 表示启动。CPU 对这个地址写 1，最终收到这个值的是 NPU 的寄存器，主存中不会因此存入一个 1。

沿图中的两条实线看，XBar 在两次访问中都按地址选路。

- **蓝线从左往右**。CPU 发起 MMIO 写，XBar 发现 0x40000000 落在寄存器地址范围内，就把请求转给 Gem5ToTlmBridge，由桥送到 NPU。
- **绿线从右往左**。NPU 启动后通过 DMA（直接内存访问）引擎主动读取输入数据。请求经 TlmToGem5Bridge 到达 XBar，目标地址落在主存范围内，XBar 就把请求送往内存。读出的数据沿绿色虚线返回 NPU。

桥负责三件事。它把 gem5 的 Packet 和 TLM 的 generic payload 对应起来，把双方的流控规则接起来，并把带延迟的操作安排在同一条仿真时间线上。寄存器写入后如何启动计算、何时发 DMA、如何通知 CPU 完成，仍由设备模型实现。

## 1. 先看端口怎么接

[端口定义 TlmBridge.py](../../../src/systemc/tlm_bridge/TlmBridge.py) 中两种桥都继承 SystemC_ScModule。gem5 侧看端口角色，SC 侧看 socket 角色。

| 桥 | 桥的 .gem5 | 桥的 .tlm | 接 XBar 时用哪侧 |
|---|---|---|---|
| Gem5ToTlmBridge | ResponsePort，接收请求 | InitiatorSocket，发出请求 | mem_side_ports |
| TlmToGem5Bridge | RequestPort，发出请求 | TargetSocket，接收请求 | cpu_side_ports |

下面是 NPU 接线示意。假设已有 system.membus 和 SC 模型，regs、dma 是示意端口名，两个 socket 均为 64 位，寄存器基址和大小仅作举例。

```python
system.mmio_bridge = Gem5ToTlmBridge64(
    addr_ranges=[AddrRange(0x40000000, size="4KiB")]
)
system.mmio_bridge.gem5 = system.membus.mem_side_ports
system.mmio_bridge.tlm = system.npu.regs

system.dma_bridge = TlmToGem5Bridge64()
system.dma_bridge.tlm = system.npu.dma
system.dma_bridge.gem5 = system.membus.cpu_side_ports
```

- 32、64、128、256、512 表示 TLM socket 总线位宽，单位是 bit。单笔数据长度由 Packet 或 payload 给出，桥没有按这个位宽自动拆包。
- 经 XBar 路由时，先检查 addr_ranges。它默认是空列表。Gem5ToTlmBridge 在 before_end_of_elaboration 中调用 sendRangeChange() 通知上游。普通转换直接传递地址，示例中访问 0x40000008，SC 端看到的仍是 0x40000008。需要寄存器偏移时应明确在哪一层减去基址。
- 实例可看 [DRAMSys 配置](../../../configs/example/dramsys.py#L44)，它将流量发生器直连桥，再接 SC 内存，并通过 Root 挂上 SystemC_Kernel。另一个例子是 [ARM 设备配置](../../../configs/example/arm/devices.py#L285)，同一个 GIC 周围能看到两个方向的桥。

### gem5 的 Packet 就是 TLM 的 generic payload 吗？

**从接口的用途看，两者都承载一次传输。** gem5 端口传递 `Packet` 指针，TLM socket 传递 `tlm_generic_payload` 引用。它们是两种不同的 C++ 对象，桥负责在两套接口之间转换字段、关联请求和响应。

gem5 还把原始请求和当前传输分开描述。

- [Request](../../../src/mem/request.hh) 记录发起方想访问什么，包括地址、请求大小、请求者 ID 和访问属性。CPU 请求还可能带有虚拟地址、指令地址等上下文。
- [Packet](../../../src/mem/packet.hh) 通过 `pkt->req` 引用 Request，同时保存当前传输的地址、大小、命令、数据指针和延迟。同一个 Request 可以关联多个 Packet。
- `tlm_generic_payload` 描述当前 TLM 事务。地址、长度、命令和数据指针有对应的标准字段。额外信息可以通过扩展携带，例如本桥用 `Gem5Extension` 保存原 Packet 指针。

**为什么要分成 Request 和 Packet？** 假设 CPU 从可缓存的普通内存地址 `0x80000008` 读 4 字节，缓存行大小为 64 字节。若发生缓存未命中，需要向下一级取回整行，而且桥就在缓存下游，数据流如下。

```text
CPU 原始 Request       地址 0x80000008，长度  4 字节
        │
        ▼
CPU → Cache 的 Packet  地址 0x80000008，长度  4 字节 ──┐
        │ 缓存未命中                                  │ 引用同一个 Request
        ▼                                             │
Cache → 桥的 Packet    地址 0x80000000，长度 64 字节 ──┘
        │ packet2payload()
        ▼
SC 收到的 payload      地址 0x80000000，长度 64 字节
```

这里的关键是 [Cache 构造下游包](../../../src/mem/cache/cache.cc#L553) 时传入了原来的 `cpu_pkt->req` 和缓存行大小 `blkSize`。[Packet 构造函数](../../../src/mem/packet.hh#L918) 把地址向下对齐到缓存行起点，并将传输长度设为整行大小。桥读取 `pkt->getAddr()` 和 `pkt->getSize()`，所以 SC 看到的是整行访问。数据返回后，缓存从行内偏移 8 的位置取出 CPU 要的 4 字节。

### 桥内部传递了什么？

先把一次访问分成三部分。**地址和命令**告诉对端要做什么，**数据指针**告诉对端去哪里读写字节，**握手和状态**告诉发起方何时能发下一笔、这笔是否成功。下面两张图都把请求发起方放在左侧，所以第 3 节的方向与总览图中的绿线相反。

| 普通读写 | gem5 Packet | TLM generic payload |
|---|---|---|
| 模拟系统里的访问地址 | `pkt->getAddr()` | `trans.get_address()` |
| 操作 | ReadReq / WriteReq | TLM_READ_COMMAND / TLM_WRITE_COMMAND |
| 字节数 | `pkt->getSize()` | `trans.get_data_length()` |
| 运行模拟器的主机上的数据指针 | `pkt->getPtr<unsigned char>()` | `trans.get_data_ptr()` |
| 完成状态 | 响应命令及错误标志 | `trans.get_response_status()` |

下面摘出 [packet2payload()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L130) 中普通读请求的核心操作，省略了对象分配和扩展处理。

```cpp
trans->set_address(packet->getAddr());
trans->set_command(tlm::TLM_READ_COMMAND);
trans->set_data_length(packet->getSize());
trans->set_streaming_width(packet->getSize());
trans->set_data_ptr(packet->getPtr<unsigned char>());
```

最后一行让两个对象指向同一块缓冲区。反方向的 [payload2packet()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L109) 创建新包时，通过 `pkt->dataStatic(trans.get_data_ptr())` 让 Packet 使用 SC 提供的缓冲区。

例如 CPU 往启动寄存器写 1，0x40000000 是给互连选路、给设备识别寄存器的地址。数值 1 的字节放在 Packet 的数据缓冲区中，SC 从数据指针读取这些字节。读寄存器时则由 SC 往这块缓冲区填值。两种操作的请求方向相同，**写数据随请求交给目标，读数据随响应交还发起方**。桥共享指针只省去了转换时的数据复制，模拟的传输仍然有时延。

## 2. gem5 发起读，SC 返回数据

![Gem5ToTlmBridge 内部读请求和响应路径](../../Gem5ToTlmBridge.png)

[查看矢量图](../../Gem5ToTlmBridge.svg) · [桥的成员变量和端口](../../../src/systemc/tlm_bridge/gem5_to_tlm.hh)

这座桥用 `packetMap[&trans]` 保存原包。比如 CPU 连续读两次同一个寄存器，地址一样，但在途的两个 payload 对象不同。回调带回哪个对象，桥就能找到对应的 Packet。

以 CPU 读 0x40000008 的 4 字节状态寄存器为例。假设这次读已到达桥，SC target 使用完整四阶段协议。源码从 [recvTimingReq](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L381) 读起。

```text
gem5 上游                     桥                             SC target
sendTimingReq(pkt) ────────→ recvTimingReq
                             packet2payload
                             nb_transport_fw(BEGIN_REQ) ───→ 接收读请求
                    true ←── 保存关联 ←──────────────────── TLM_ACCEPTED

                             nb_transport_bw(END_REQ) ←───── 请求已接收
                             pec 清空 blockingRequest        可以继续处理这笔读

                             nb_transport_bw(BEGIN_RESP) ←── 填好数据和状态
recvTimingResp(pkt) ←─────── pec → sendTimingResp
                    true ──→ nb_transport_fw(END_RESP) ───→ 响应握手完成
                             清除关联，释放桥持有的引用
```

**读数据怎么回来？** [packet2payload](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L130) 取出 pkt 的数据指针交给 trans.set_data_ptr()。target 把 4 字节写到 trans.get_data_ptr() 指向的缓冲区，并设置响应状态。桥通过 packetMap[&trans] 找回原包，调用 setPacketResponse() 转换状态，再把包送回上游。普通路径中双方共享这块数据缓冲区，无需在响应时另拷一次。

**什么时候能发下一笔？** [pec](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L220) 处理 END_REQ 时就释放请求通道。如果 target 直接发 BEGIN_RESP，也会结束对应的请求阶段。因此 A 已经 END_REQ、还没返回数据时，B 就能进入桥。blockingRequest 只记录当前占用请求阶段的事务，packetMap 可以同时保存多笔尚未完成的事务。

第一次调用 nb_transport_fw 的返回值决定接下来怎么走。

| 返回值 | 当前代码的动作 |
|---|---|
| TLM_ACCEPTED | 记录关联，等 target 通过 nb_transport_bw 回调 |
| TLM_UPDATED | 取返回的 END_REQ 或 BEGIN_RESP，按 delay 安排 pec 事件 |
| TLM_COMPLETED | 断言 phase 为 END_RESP，释放所持引用。该分支没有调用 sendTimingResp，需要 gem5 响应的读请求应特别核对 target 的返回方式 |

### 如果其中一边忙了

- **请求堵住**。A 尚未 END_REQ，B 到达。桥设置 needToSendRequestRetry 并返回 false。B 由 gem5 上游保留。A 释放请求通道后，桥调用 sendRetryReq()，上游再发 B。
- **响应堵住**。sendTimingResp 返回 false 时，桥保存 blockingResponse，暂缓 END_RESP。等上游触发 [recvRespRetry](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L488)，桥重发响应，成功后才通知 SC 结束。当前实现断言这次重发成功。

这里的 true 只说明接收方接下了当前传输。CPU 能拿到读结果还要等响应沿原路径返回。

## 3. SC 主动读 gem5 内存

![TlmToGem5Bridge 内部读请求和响应路径](../../TlmToGem5Bridge.png)

[查看矢量图](../../TlmToGem5Bridge.svg) · [桥的成员变量和端口](../../../src/systemc/tlm_bridge/tlm_to_gem5.hh)

这座桥把返回路径的信息放在 Packet 自己的发送方状态栈里。发包时 `pushSenderState` 保存对原 payload 的引用，回包时 `popSenderState` 取回。桥用它定位该通知的事务，实际的 64 字节读数据放在 DMA 提供的缓冲区里。

换成 NPU 发起一次 64 字节 DMA 读。此时 SC 是 initiator，桥是 target。看 [tlm_to_gem5.cc](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L348)。

1. SC 调用 nb_transport_fw(BEGIN_REQ, delay)。桥检查参数，对有效事务调用 acquire() 和 peq.notify(trans, phase, delay)，返回 TLM_ACCEPTED。PEQ 是按仿真时间触发回调的事务队列。此刻 gem5 可能还没见到请求。
2. 到期后 peq_cb 调用 [handleBeginReq](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L251)。payload2packet 创建 Request 和 ReadReq，pkt->dataStatic(trans.get_data_ptr()) 让包使用 SC 的缓冲区。桥把记录原事务的 TlmSenderState 压到包上，再调用 bmp.sendTimingReq(pkt)。
3. gem5 接收成功，桥通过反向回调发 END_REQ。如果返回 false，桥保留 pendingRequest 和 pendingPacket，等 recvReqRetry() 重发成功才发 END_REQ。此时 SC 应等通知，不能自己再提交同一笔请求。
4. 内存填好数据，响应回到 [recvTimingResp](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L511)。桥弹出 TlmSenderState，找回原 trans，转换响应状态，向 SC 发 BEGIN_RESP。SC 从原缓冲区取数据。
5. 如果 SC 返回 TLM_ACCEPTED，桥置 responseInProgress，等待 END_RESP。期间另一笔 gem5 响应到达，桥返回 false。收到 END_RESP 后，handleEndResp 调用 sendRetryResp() 通知 gem5 重发被拒的响应。如果 SC 直接返回 TLM_COMPLETED 或 TLM_UPDATED 加 END_RESP，响应阶段当场结束。

**写 SC 发起端时要注意**，这条非阻塞路径会 acquire()，payload 必须配有内存管理器，并保证事务和数据缓冲区在使用期间有效。普通连续读写设置 streaming_width 为数据长度，byte_enable_ptr 置空。非空 byte enable 或 streaming_width 小于长度会分别触发 BYTE_ENABLE 或 BURST 错误，直接返回 TLM_COMPLETED，请求不会进入 gem5。

### 堵住时，谁保留数据，谁负责重试？

| 受阻位置 | 谁保留待发送的包 | 恢复条件 |
|---|---|---|
| Gem5ToTlmBridge 暂时接不了新请求 | gem5 上游保留新包，桥只记下需要通知 | 前一笔请求阶段结束，桥发 sendRetryReq |
| Gem5ToTlmBridge 送不出响应 | 桥用 blockingResponse 和 packetMap 定位包 | 上游通知 recvRespRetry，桥重发 |
| TlmToGem5Bridge 送不出请求 | 桥保存 pendingPacket 和 pendingRequest | 下游通知 recvReqRetry，桥重发 |
| TlmToGem5Bridge 暂时接不了新响应 | gem5 下游保留响应包，桥设置 needToSendRetry | SC 结束前一笔响应，桥发 sendRetryResp |

### 一笔访问连续穿过两座桥怎么办？

例如 gem5 → SC 互连 → gem5 内存。第一座桥把原 Packet 指针放进 [Gem5Extension](../../../src/systemc/tlm_bridge/sc_ext.cc#L115)。第二座桥在 [payload2packet](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L109) 发现这个扩展，就能复用原包。回包时它也会检查扩展，避免删除原包。反过来 SC → gem5 → SC 时，packet2payload 能通过 TlmSenderState 找回原 payload，并同步可能发生变化的地址。

## 4. gem5 与 SystemC 的时间同步与事件调度机制

**在 gem5 内置的 SystemC 内核中，双方共用一条仿真时间线。** CPU 和 NPU 可以有不同的时钟周期。只要把各自的事件排到正确的 tick，就能按时间顺序交互。

![gem5 与 SystemC 仿真时间同步原理](../../tlm_time_sync.png)

[打开 SVG 矢量图](../../tlm_time_sync.svg)

### 4.1 统一仿真时间基准

SC 模型调用 [sc_time_stamp()](../../../src/systemc/core/sc_main.cc#L127) 时，内部执行的关键语句是：

```cpp
tstamp = sc_time::from_value(::sc_gem5::scheduler.getCurTick());
```

因此，在这条时间线上，gem5 的 `curTick()` 为 100 时，SC 的 `sc_time_stamp().value()` 也为 100。这里的 100 是仿真时间分辨率单位，换算成 CPU 周期还要知道 CPU 的时钟周期。

### 4.2 SystemC 调度器接入 gem5 EventQueue

初始化时，[Kernel](../../../src/systemc/core/kernel.cc#L61) 调用 `scheduler.setEventQueue(eventQueue())`，让 SystemC 调度器使用该内核所在的 gem5 事件队列。在 [Scheduler](../../../src/systemc/core/scheduler.hh#L240) 中，`eq` 保存这个队列的指针，`getCurTick()` 从它读取当前时间。初始化完成后，调度器通过 [eq->schedule(event, tick)](../../../src/systemc/core/scheduler.hh#L437) 把事件放入同一个队列。下面两类事件分别负责处理到期通知和运行就绪进程。

| gem5 队列里的事件 | 如何接入 gem5 | 执行时做什么 |
|---|---|---|
| [TimeSlot](../../../src/systemc/core/scheduler.hh#L152) | 继承 `gem5::Event` | [process()](../../../src/systemc/core/scheduler.hh#L549) 逐个执行这个时间槽内到期的 SC 通知，可能唤醒多个进程 |
| [readyEvent](../../../src/systemc/core/scheduler.hh#L468) | 用 `MemberEventWrapper` 包装 `Scheduler::runReady` | 运行就绪进程、更新通道、处理零延迟通知 |

### 4.3 gem5 事件调度与执行流程

**gem5 决定何时调用 SystemC 调度器，SystemC 调度器决定哪些进程可以运行。** 两者的连接点是 gem5 的事件接口 `Event::process()`。下面以定时唤醒一个 NPU 线程为例。

```text
SystemC 线程执行 wait(10, SC_NS)
    │  注册超时通知，线程让出执行权
    ▼
Scheduler::schedule() ──→ 将到期时间相同的通知放入同一个 TimeSlot
    │  新建时间槽时调用 eq->schedule(slot, 到期 tick)
    ▼
gem5 EventQueue  ←── CPU、Cache 等模型也向这里登记事件
    │
    │  doSimLoop() 反复调用 serviceOne()
    │  每次取出一个事件，设置当前 tick，再调用 event->process()
    │
    ├─ 取到 TimeSlot（110 ns）
    │     └─ TimeSlot::process() → Process::timeout() → ready()
    │           └─ 将线程放入 SC 就绪队列，安排当前 tick 的 readyEvent
    │
    └─ 取到 readyEvent（仍为 110 ns）
          └─ Scheduler::runReady() → 运行就绪进程
                └─ NPU 线程从 wait() 后一行继续执行
```

[doSimLoop()](../../../src/sim/simulate.cc#L293) 反复调用 [EventQueue::serviceOne()](../../../src/sim/eventq.cc#L224)。下面摘出后者的关键步骤，省略出队、跟踪和退出处理。

```cpp
Event *event = head;
// 从队列移除该事件
if (!event->squashed()) {
    setCurTick(event->when());
    event->process();
}
```

`setCurTick()` 将队列时间设为事件的到期时间。同一 tick 的多个事件可以依次执行。通过 C++ 虚函数分派，`process()` 会调用具体事件的实现，主循环无需为 SystemC 单独写分支。

### 4.4 SystemC 进程的挂起与唤醒

假设下面的函数已注册为 `SC_THREAD`，在 100 ns 收到启动通知。示例只演示一次计算。

```cpp
void NPU::compute()
{
    wait(start_event);
    wait(10, SC_NS);
    done.write(true);
}
```

1. **100 ns，线程让出执行权。** [wait()](../../../src/systemc/core/sc_module.cc#L709) 调用 [Process::setTimeout()](../../../src/systemc/core/process.cc#L311) 登记超时通知，再调用 `scheduler.yield()`。调度器把通知放入 110 ns 对应的时间槽。仿真初始化完成后，新建时间槽通过 [eq->schedule()](../../../src/systemc/core/scheduler.hh#L437) 进入 gem5 队列。
2. **100 到 110 ns，其他模型继续运行。** 例如 Cache 有一笔响应在 105 ns 到期，gem5 会先处理它。等待 10 ns 的只有这个 NPU 线程。
3. **110 ns，超时通知使线程就绪。** [Process::timeout()](../../../src/systemc/core/process.cc#L318) 调用 `ready()`。正常情况下，[Scheduler::ready()](../../../src/systemc/core/scheduler.cc#L199) 将线程加入 `readyListThreads`。如果当前 tick 已经安排了 [readyEvent](../../../src/systemc/core/scheduler.cc#L266)，就不用为每个线程重复入队。
4. **仍在 110 ns，线程恢复执行。** gem5 取到 `readyEvent` 后调用 `runReady()`。轮到这个线程运行时，它从 `wait()` 返回，执行 `done.write(true)`。若 `done` 是 `sc_signal<bool>`，新值在通道更新阶段提交。

### 4.5 Delta Cycle 与事件优先级

**为什么同一时刻要分两次调度？** 先收集到期通知，再运行被唤醒的进程。gem5 在同一 tick 优先执行优先级数值较小的事件。[TimeSlot](../../../src/systemc/core/scheduler.hh#L155) 使用 [Default_Pri = 0](../../../src/sim/eventq.hh#L182)，[readyEvent 的优先级](../../../src/systemc/core/scheduler.hh#L429) 为 3。因此，同一 tick 已在队列中的默认优先级事件先于 readyEvent 执行。两次调度之间可以穿插其他事件，不会额外消耗一个 tick。

同一个 tick 内还可以运行多轮 SystemC 调度。以本节原理图底部的 tick 100 为例，进程 A 写入信号，通道在更新阶段提交新值，值变化通知又唤醒进程 B。B 可以在下一轮 delta cycle 读到新值，此时仍是 tick 100。**调度轮次增加了，仿真时间保持不变。**

源码中，[Scheduler::schedule](../../../src/systemc/core/scheduler.hh#L253) 把零延迟通知放进 `deltas`，把非零延迟通知按到期 tick 归入 `TimeSlot`，再将该时间槽作为 gem5 事件调度。[Scheduler::runReady](../../../src/systemc/core/scheduler.cc#L287) 依次处理就绪进程、通道更新和 delta 通知。

### 4.6 TLM Bridge 的延迟传递机制

回到第 4 节开头的原理图。假设 SC target 在 tick 100 调用 [nb_transport_bw](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L560)，传入 `BEGIN_RESP` 和 `delay.value() == 30`。

1. **tick 100**，桥执行 `system->schedule(event, curTick() + delay.value())`，把处理响应的事件排到 tick 130，随后向 SC 返回 `TLM_ACCEPTED`。
2. **tick 115**，假设队列中还有一次 CPU 唤醒，gem5 就先处理它。桥登记未来的事件时不会让全系统立即跳过这 30 tick。
3. **tick 130**，队列触发 `pec()`，桥尝试 `sendTimingResp()`。若上游拒收，仍需等待重试，所以 130 是首次尝试交付响应的时间。

反方向也是同一条时间线。SC 发起 DMA 时，[TlmToGem5Bridge](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L348) 先用 `peq.notify(trans, phase, delay)` 登记事务。到期后 `peq_cb()` 才处理 `BEGIN_REQ`，尝试向 gem5 发包。

#### 分析传输时延时要注意什么？

- gem5 → SC 的请求和 SC → gem5 路径上返回的 gem5 响应，都将 headerDelay 通过 sc_time::from_value 转成时间标注，然后清零 headerDelay 和 payloadDelay。
- [源码注释](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L411) 明确指出请求的 payloadDelay 被丢弃，期望 SC target 通过推迟 END_REQ 模拟数据接收时间。假设 XBar 传数据要 20 tick，target 只等 5 tick 就发 END_REQ，桥可能过早放行下一笔。分析带宽时要一起检查这两个时间。

## 5. 其他访问模式与调试入口

| 用途 | gem5 发起 | SC 发起 |
|---|---|---|
| Timing，异步请求与响应 | recvTimingReq → nb_transport_fw | nb_transport_fw → PEQ → sendTimingReq |
| Atomic，同步完成并返回时延 | recvAtomic → b_transport | b_transport → sendAtomic 或 sendAtomicBackdoor |
| Functional，调试读写 | recvFunctional → transport_dbg | transport_dbg → sendFunctional |
| 直接内存访问授权 | get_direct_mem_ptr 获取 DMI，包装成 MemBackdoor | 通过 gem5 backdoor 提供 DMI |

[TlmToGem5Bridge 初始化](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L621) 根据 system 的内存模式注册非阻塞或阻塞回调。这里 Atomic 表示仿真访问模式。原子读改写操作另有 AtomicExtension。DMI 允许直接访问获授权的内存区间，使用方还要处理授权失效。

排查卡住的读请求时，建议按最后看到的事件往下查。

| 最后观察到的现象 | 下一处检查 |
|---|---|
| CPU 发了 MMIO，桥没收到 | XBar 接线、地址范围，以及访问是否实际到达这条总线 |
| 第一笔进去了，第二笔一直返回 false | blockingRequest 是否清空，target 是否发了 END_REQ 或 BEGIN_RESP |
| SC 已给出数据，CPU 仍在等 | pec 的调度时间、sendTimingResp 的返回值、recvRespRetry 是否到达 |
| DMA 收到 TLM_ACCEPTED，等不到 END_REQ | peq_cb 是否执行，pendingPacket 是否在等 gem5 的 recvReqRetry |
| DMA 第一笔有响应，后续响应堵住 | SC 是否结束前一笔响应，responseInProgress 是否清零 |

跟踪时同时记录 curTick()、地址、Packet 指针、payload 指针和 phase。连续多次读同一地址时，用指针对照 packetMap 和 TlmSenderState，就能区分各笔仍在途的请求。

### 源码细读：为什么 BridgeResponsePort 会收到请求？

`ResponsePort` 按端口在事务中的角色命名。CPU 读 SystemC 设备寄存器时，桥在 gem5 总线一侧扮演应答方：同一个端口接收读请求，稍后送回读响应。Python 配置中的 `bridge.gem5` 对应 C++ 成员 `bridgeResponsePort`，这个映射可以在 `gem5_getPort("gem5")` 的分支里看到。

1. XBar 的请求端口调用 `sendTimingReq(pkt)`，对端进入 `BridgeResponsePort::recvTimingReq(pkt)`。
2. 端口执行 `return bridge.recvTimingReq(pkt);`。`bridge` 是构造时保存的外层桥对象引用。外层桥检查请求通道是否空闲，接受时用 `packet2payload` 准备 TLM 事务，再通过 initiator socket 发出 `BEGIN_REQ`。
3. 在常见的异步响应路径上，SystemC target 返回 `BEGIN_RESP`。外层桥找到对应的 packet，准备好响应后调用 `bridgeResponsePort.sendTimingResp(packet)`，把读结果送回 XBar。

请求和响应都可能遇到背压。若第 2 步请求通道正忙，端口把外层桥返回的 `false` 原样传给上游；通道释放后，桥调用 `sendRetryReq()` 通知上游重发。若第 3 步上游暂时收不下响应，则由上游稍后触发端口的 `recvRespRetry()`，端口转交外层桥重新发送响应。

对照阅读：[端口类及其转发方法](../../../src/systemc/tlm_bridge/gem5_to_tlm.hh)、[外层桥的请求处理、响应处理和端口映射](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc)。
