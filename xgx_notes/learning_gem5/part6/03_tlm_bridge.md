# 03 · gem5 与 SystemC 的 TLM 桥接

[Part 6 目录](README.md) · [上一章 · SystemC 调度器](02_systemc_scheduler.md) · [双桥实验指南](../../tlm_bridge_learning_path.md)

## 1. 为什么需要 TLM Bridge？

共享仿真时间后，gem5 的 CPU 和 SystemC 的 NPU 仍使用不同的通信接口。gem5 通过端口传递 `Packet`，SystemC 的事务级建模接口（Transaction-Level Modeling，TLM）通过 socket 传递描述一次操作的事务对象。**TLM Bridge 转换事务字段，协调两侧的流控，并按标注的延迟安排处理动作。**

下面以 gem5 内置 SystemC 内核和普通 timing 读写为例。寄存器写入后如何启动计算、何时发起 DMA、如何报告完成，都由设备模型决定。

![gem5 与 SystemC 双向访存架构](../../tlm_bridge.png)

[打开 SVG 矢量图](../../tlm_bridge.svg)

图中的 XBar（交叉开关）根据物理地址选择目标端口，多个请求争用同一输出时还要仲裁。沿两条实线看，NPU 在不同访问中扮演不同的角色。

- **蓝线由 CPU 发起。** 设备寄存器映射到一段物理地址，CPU 可以用普通读写指令访问它们，这就是内存映射 I/O（MMIO）。XBar 将这段地址的请求交给 `Gem5ToTlmBridge`，再由桥访问 NPU 的寄存器接口。
- **绿线由 NPU 发起。** NPU 的直接内存访问（DMA）引擎主动读取输入数据。`TlmToGem5Bridge` 将请求送入 XBar，XBar 按地址转发给主存，读数据沿绿色虚线返回。

**按请求发起方选择桥的方向。** 一笔请求及其响应可以通过同一座桥。图中需要两座桥，是因为 CPU 写寄存器和 NPU 读主存是两笔独立访问，发起方不同。

## 2. 两侧的端口怎么接？

### 2.1 怎样判断接口角色？

TLM 中，主动发起事务的一端称为发起方（initiator），通过 initiator socket 发出请求。接收并处理事务的一端称为目标方（target），通过 target socket 接收请求。

gem5 的 `RequestPort` 发出请求并接收响应，`ResponsePort` 接收请求并发出响应。因此从 CPU 看，桥接收 MMIO 请求，使用 `ResponsePort`。从 NPU 寄存器看，同一座桥又是发起访问的 initiator。

[端口定义 TlmBridge.py](../../../src/systemc/tlm_bridge/TlmBridge.py) 中两种桥都继承 `SystemC_ScModule`。gem5 侧看端口角色，SystemC 侧看 socket 角色。

| 桥 | 桥的 .gem5 | 桥的 .tlm | 接 XBar 时用哪侧 |
|---|---|---|---|
| Gem5ToTlmBridge | ResponsePort，接收请求 | InitiatorSocket，发出请求 | mem_side_ports |
| TlmToGem5Bridge | RequestPort，发出请求 | TargetSocket，接收请求 | cpu_side_ports |

<details>
<summary>从 Python 的 bridge.gem5 追到 C++ 的 BridgeResponsePort</summary>

[gem5_getPort()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L603) 把名为 `gem5` 的端口映射到成员 `bridgeResponsePort`。在 [BridgeResponsePort](../../../src/systemc/tlm_bridge/gem5_to_tlm.hh#L96) 中，`recvTimingReq(pkt)` 将请求转交给外层桥的同名函数，并把布尔返回值原样交给上游。稍后外层桥通过这个端口调用 `sendTimingResp(pkt)` 返回响应。

</details>

### 2.2 在 Python 中连接 NPU

以下是接线片段。假设已有 `system.membus`、SystemC 内核和 NPU 模型。`regs`、`dma` 是示意端口名，两个 socket 的总线位宽均为 64 bit。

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

类名后缀 32、64、128、256、512 表示 socket 位宽，单位是 bit。单笔传输的字节数由 Packet 或 payload 指定，桥不会按位宽自动拆分事务。

`Gem5ToTlmBridge` 的 `addr_ranges` 默认是空列表。经 XBar 访问时，桥在 `before_end_of_elaboration()` 中调用 `sendRangeChange()` 通知上游地址范围。这里的 4 KiB 范围从 `0x40000000` 开始。访问 `0x40000008` 时，普通转换保留完整地址，设备要用寄存器偏移时还需减去基址。

仓库里可以对照两种配置。[DRAMSys](../../../configs/example/dramsys.py#L44) 把流量发生器直连到桥，再连接 SystemC 内存，并通过 Root 挂载 SystemC 内核。[ARM 设备配置](../../../configs/example/arm/devices.py#L285) 展示了同一个 GIC 周围两个方向的桥。

## 3. 一笔 TLM 事务怎样从请求走到响应？

### 3.1 四个阶段和两个调用方向

[非阻塞接口](../../../src/systemc/ext/tlm_core/2/interfaces/fw_bw_ifs.hh#L31) 允许函数先返回，之后再通过回调推进事务。`nb_transport_fw()` 从发起方调到目标方，`nb_transport_bw()` 从目标方调回发起方。箭头表示函数调用方向，具体处于哪个[阶段](../../../src/systemc/ext/tlm_core/2/generic_payload/phase.hh)由 `phase` 指明。

```mermaid
sequenceDiagram
    participant I as Initiator
    participant T as Target
    I->>T: nb_transport_fw · BEGIN_REQ
    T-->>I: nb_transport_bw · END_REQ
    Note over I,T: 请求阶段结束，可以开始下一笔请求
    T-->>I: nb_transport_bw · BEGIN_RESP
    I->>T: nb_transport_fw · END_RESP
    Note over I,T: 响应阶段结束
```

`BEGIN_REQ` 开始传递请求，`END_REQ` 表示请求阶段结束。读数据准备好后，目标方用 `BEGIN_RESP` 开始响应，发起方用 `END_RESP` 结束响应。**请求阶段结束时，读数据可能还没有返回。** 这使同一通路可以有多笔尚未完成的事务。

### 3.2 为什么日志中可能看不到四次调用？

每次调用还会返回一个同步状态。它描述事务接下来怎样推进，读写是否成功则要检查 payload 的响应状态。

| 返回值 | 如何继续 |
|---|---|
| `TLM_ACCEPTED` | 接受当前阶段，按协议等待后续交互 |
| `TLM_UPDATED` | 调用方读取返回的阶段和延迟，例如直接得到 `END_REQ`，省去一次反向调用 |
| `TLM_COMPLETED` | 本次事务的阶段交互结束，仍要检查响应状态和标注的完成时间 |

上图画的是完整四阶段路径。目标方也可以直接开始返回响应，隐含结束对应的请求阶段。两座桥对返回值的具体处理见第 5、6 节。

## 4. Packet 与 generic payload 怎样对应？

gem5 端口传递 `Packet` 指针，TLM socket 传递 `tlm_generic_payload` 引用。它们是两种不同的 C++ 对象，桥负责在两套接口之间转换字段、关联请求和响应。

gem5 还把原始请求和当前传输分开描述。

- [Request](../../../src/mem/request.hh) 记录发起方想访问什么，包括地址、请求大小、请求者 ID 和访问属性。CPU 请求还可能带有虚拟地址、指令地址等上下文。
- [Packet](../../../src/mem/packet.hh) 通过 `pkt->req` 引用 Request，同时保存当前传输的地址、大小、命令、数据指针和延迟。同一个 Request 可以关联多个 Packet。
- `tlm_generic_payload` 描述当前 TLM 事务。地址、长度、命令和数据指针有对应的标准字段。额外信息可以通过扩展携带，例如本桥用 `Gem5Extension` 保存原 Packet 指针。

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

最后一行让两个对象指向同一块缓冲区。反方向的 [payload2packet()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L109) 创建新包时，通过 `pkt->dataStatic(trans.get_data_ptr())` 让 Packet 使用 SystemC 提供的缓冲区。

要区分两种地址。`0x40000000` 是模拟系统里的寄存器地址，XBar 用它选路。`get_data_ptr()` 返回运行模拟器的主机上的缓冲区指针，设备通过它读取写入值，或填入要返回的读数据。**共享缓冲区省去了转换时的数据复制，模拟的传输仍有时延。**

<details>
<summary>为什么 CPU 只读 4 B，桥却可能看到 64 B？</summary>

**以 Classic 缓存的普通读未命中为例。** 假设 CPU 从可缓存的普通内存地址 `0x80000008` 读 4 字节，缓存行大小为 64 字节。若发生缓存未命中，需要向下一级取回整行，而且桥就在缓存下游，数据流如下。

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
SystemC 收到的 payload 地址 0x80000000，长度 64 字节
```

这里的关键是 [Cache 构造下游包](../../../src/mem/cache/cache.cc#L553) 时传入了原来的 `cpu_pkt->req` 和缓存行大小 `blkSize`。[Packet 构造函数](../../../src/mem/packet.hh#L918) 把地址向下对齐到缓存行起点，并将传输长度设为整行大小。桥读取 `pkt->getAddr()` 和 `pkt->getSize()`，所以 SystemC 看到的是整行访问。数据返回后，缓存从行内偏移 8 的位置取出 CPU 要的 4 字节。

</details>

## 5. Gem5ToTlmBridge：CPU 读取设备寄存器

本节和下一节的内部图都把请求发起方放在左边。因此下一节的 DMA 读在内部图中从左向右，在总览图中沿绿线从右向左。

![Gem5ToTlmBridge 内部读请求和响应路径](../../Gem5ToTlmBridge.png)

[查看矢量图](../../Gem5ToTlmBridge.svg) · [桥的成员变量和端口](../../../src/systemc/tlm_bridge/gem5_to_tlm.hh)

### 5.1 请求、关联与响应

假设 CPU 读取地址 `0x40000008` 上的 4 B 状态寄存器。图中选用完整四阶段，省略 XBar 内部路由，假设两侧都能立即接收传输。

```mermaid
sequenceDiagram
    participant G as gem5 上游
    participant B as Gem5ToTlmBridge
    participant T as SystemC 寄存器接口
    G->>B: sendTimingReq · ReadReq
    B->>T: BEGIN_REQ
    T-->>B: TLM_ACCEPTED
    B-->>G: true
    T-->>B: END_REQ
    Note over B: 到期执行 pec，释放请求通道
    T-->>B: BEGIN_RESP · 数据和状态已准备好
    B->>G: sendTimingResp · ReadResp
    G-->>B: true
    B->>T: END_RESP
```

1. **入口与转换。** [recvTimingReq()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L381) 检查请求通道，调用 `packet2payload()`，再通过 initiator socket 发送 `BEGIN_REQ`。
2. **关联。** 在图示路径上，桥用 `packetMap[&trans]` 保存原 Packet，另用 `blockingRequest` 指向占用请求通道的事务。即使两次读取的寄存器地址相同，两个在途 payload 仍可分别找到自己的 Packet。
3. **释放通道。** [pec()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L220) 处理 `END_REQ` 时清空 `blockingRequest`。若该请求直接进入 `BEGIN_RESP`，也会释放请求通道。此时下一笔请求可以进入，前一笔仍可能保存在 `packetMap` 中。
4. **返回结果。** 目标方把数据填入共享缓冲区并设置状态。桥处理 `BEGIN_RESP` 时找回原包，必要时调用 `setPacketResponse()`，再发出响应。上游接收后，桥发送 `END_RESP`、移除关联并释放所持引用。

<details>
<summary>源码分支 · 第一次调用 nb_transport_fw 的返回值</summary>

| 返回值 | 当前代码的动作 |
|---|---|
| TLM_ACCEPTED | 记录关联，等待目标方通过 `nb_transport_bw()` 回调 |
| TLM_UPDATED | 读取返回的 `END_REQ` 或 `BEGIN_RESP`，按 `delay` 调度 `pec()` |
| TLM_COMPLETED | 断言 `phase` 为 `END_RESP`，然后释放所持引用。该分支未调用 `sendTimingResp()`。如果读请求需要 gem5 响应，应核对目标方的返回方式 |

具体判断见 [recvTimingReq() 的返回值分支](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L443)。表中行为针对当前桥实现。

</details>

### 5.2 请求或响应被拒绝时怎么办？

- **请求受阻。** 若前一笔仍占用请求通道，桥设置 `needToSendRequestRetry` 并返回 `false`。上游保留新包，收到 `sendRetryReq()` 通知后再发。
- **响应受阻。** 若 `sendTimingResp()` 返回 `false`，桥用 `blockingResponse` 记住事务并推迟 `END_RESP`。上游调用 [recvRespRetry()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L488) 后，桥重发响应。当前实现断言这次重发成功。

## 6. TlmToGem5Bridge：NPU 读取 gem5 主存

![TlmToGem5Bridge 内部读请求和响应路径](../../TlmToGem5Bridge.png)

[查看矢量图](../../TlmToGem5Bridge.svg) · [桥的成员变量和端口](../../../src/systemc/tlm_bridge/tlm_to_gem5.hh)

### 6.1 请求、关联与响应

现在 NPU 的 DMA 引擎是 initiator，桥是 target。假设 DMA 读 64 B，gem5 下游接受请求，NPU 通过单独的 `END_RESP` 结束响应。

```mermaid
sequenceDiagram
    participant I as SystemC DMA 引擎
    participant B as TlmToGem5Bridge
    participant G as gem5 下游
    I->>B: BEGIN_REQ · 带 delay
    B-->>I: 返回 TLM_ACCEPTED，已进入 PEQ
    Note over B: PEQ 到期，转换事务并记录返回路径
    B->>G: sendTimingReq · ReadReq
    G-->>B: true
    B-->>I: END_REQ
    I-->>B: 返回 TLM_ACCEPTED
    G->>B: ReadResp · 共享缓冲区已有数据
    B-->>I: BEGIN_RESP
    I-->>B: 返回 TLM_ACCEPTED，稍后结束响应
    I->>B: END_RESP
```

1. **入口与调度。** [nb_transport_fw()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L348) 检查参数。对有效事务，桥调用 `acquire()`，通过 `peq.notify(trans, phase, delay)` 登记到事务事件队列（Payload Event Queue，PEQ），返回 `TLM_ACCEPTED`。这时 gem5 下游可能还没见到请求。
2. **转换与关联。** 延迟到期后，[peq_cb()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L331) 调用 [handleBeginReq()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L251)。桥为普通 DMA 读创建 Request 和 Packet，让 Packet 引用 DMA 提供的缓冲区，再用 `pushSenderState()` 将指向原 payload 的 `TlmSenderState` 压到 Packet 的状态栈上。
3. **释放通道。** 桥调用 `bmp.sendTimingReq(pkt)`。下游接受请求后，桥才向 DMA 引擎发送 `END_REQ`。
4. **返回结果。** [recvTimingResp()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L511) 调用 `popSenderState()` 找回原事务，转换响应状态，再发出 `BEGIN_RESP`。DMA 引擎从原缓冲区取得数据。若发起方返回 `TLM_ACCEPTED`，桥等待 `END_RESP`。若返回 `TLM_COMPLETED` 或 `TLM_UPDATED` 并将阶段设为 `END_RESP`，桥就不再等待单独的结束通知。

<details>
<summary>实现限制 · payload 的生命周期和属性</summary>

这条非阻塞路径调用 `acquire()`，因此 payload 需要内存管理器。发起方还要保证数据缓冲区在事务使用期间有效。普通连续读写可令 `streaming_width` 等于数据长度，`byte_enable_ptr` 为空。

当前实现对非空 byte enable 返回 `TLM_BYTE_ENABLE_ERROR_RESPONSE`，对流宽小于数据长度的事务返回 `TLM_BURST_ERROR_RESPONSE`。这两条路径都直接返回 `TLM_COMPLETED`，请求不会进入 gem5。

</details>

### 6.2 请求或响应被拒绝时怎么办？

- **请求受阻。** 当 `sendTimingReq()` 返回 `false` 时，桥保留 `pendingRequest` 和 `pendingPacket`。等 [recvReqRetry()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L559) 通知后重发，成功后再发 `END_REQ`。DMA 引擎不应重复提交已被桥接受的事务。
- **响应受阻。** 若前一笔还在等 `END_RESP`，`responseInProgress` 为真。桥拒绝新的 gem5 响应并设置 `needToSendRetry`。处理前一笔的 [handleEndResp()](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L283) 时，桥调用 `sendRetryResp()` 通知下游重发。

### 6.3 两个方向的重试对照

在 gem5 timing 接口上，`true` 表示接收了当前传输。若返回 `false`，发送方保留这次传输，等待接收方通知重试。沿这条规则看，桥有时负责保留 Packet，有时只负责发送通知。

| 受阻位置 | 谁保留待发送的包 | 恢复条件 |
|---|---|---|
| Gem5ToTlmBridge 暂时接不了新请求 | gem5 上游保留新包，桥只记下需要通知 | 前一笔请求阶段结束，桥发 sendRetryReq |
| Gem5ToTlmBridge 送不出响应 | 桥用 blockingResponse 和 packetMap 定位包 | 上游通知 recvRespRetry，桥重发 |
| TlmToGem5Bridge 送不出请求 | 桥保存 pendingPacket 和 pendingRequest | 下游通知 recvReqRetry，桥重发 |
| TlmToGem5Bridge 暂时接不了新响应 | gem5 下游保留响应包，桥设置 needToSendRetry | SystemC 结束前一笔响应，桥发 sendRetryResp |

<details>
<summary>双桥串联时怎样复用原来的事务？</summary>

例如 gem5 → SystemC 互连 → gem5 内存。第一座桥把原 Packet 指针放进 [Gem5Extension](../../../src/systemc/tlm_bridge/sc_ext.cc#L115)。第二座桥在 [payload2packet](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L109) 发现这个扩展，就能复用原包。回包时它也会检查扩展，避免删除原包。反过来 SystemC → gem5 → SystemC 时，packet2payload 能通过 TlmSenderState 找回原 payload，并同步可能发生变化的地址。

[配套脚本](../experiments/tlm_bridge_loopback.py) 将两座桥直接相连，路径是流量发生器 → Gem5ToTlmBridge → TlmToGem5Bridge → SimpleMemory。这条路径上的两次接口转换属于同一笔读请求，和 NPU 自己发起另一笔 DMA 的情况不同。

</details>

<a id="delay"></a>

## 7. 延迟标注怎样变成一次事件调度？

TLM 调用中的 `delay` 指定阶段相对于当前时刻的延迟。**函数返回的时刻、阶段生效的时刻和对端接收成功的时刻可能不同。** 对照[上一章的时间同步图](../../tlm_time_sync.svg)，假设 SystemC 目标方在 tick 100 调用 [nb_transport_bw()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L560)，传入 `BEGIN_RESP` 和 `delay.value() == 30`。

| 时刻 | Gem5ToTlmBridge 与事件队列的动作 |
|---|---|
| tick 100 | 桥执行 `system->schedule(event, curTick() + delay.value())`，安排 tick 130 的回调，返回 `TLM_ACCEPTED` |
| tick 115 | 若有一笔 CPU 唤醒事件到期，gem5 先执行它 |
| tick 130 | `pec()` 尝试发送响应。若上游拒收，仍需等待重试 |

若 `END_REQ` 和 `BEGIN_RESP` 被安排在同一 tick，[getPriorityOfTlmPhase()](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L84) 将前者设为默认优先级减一，后者使用默认优先级。按[事件队列的排序规则](01_event_queue.md)，两者都在队列中时先处理 `END_REQ`，顺序无需依赖插入先后。

反方向的 DMA 读使用 `peq.notify()` 登记阶段和延迟。时间到达后，`peq_cb()` 才处理 `BEGIN_REQ` 并尝试向 gem5 发送请求。

### 分析带宽时还要核对哪些延迟？

gem5 向 SystemC 发送请求，以及 gem5 为 SystemC 发起的事务返回响应时，桥都将 `headerDelay` 经 `sc_time::from_value()` 转为时间标注，再清零 `headerDelay` 和 `payloadDelay`。

[请求路径的源码注释](../../../src/systemc/tlm_bridge/gem5_to_tlm.cc#L411) 特别说明，这里丢弃了 `payloadDelay`，期望 SystemC 目标方通过推迟 `END_REQ` 模拟数据接收时间。如果 XBar 需要 20 tick 传完数据，目标方却只等 5 tick 就结束请求阶段，桥就可能过早放行下一笔。测带宽时要同时检查这两个时间。

## 8. 其他访问模式与调试入口

| 用途 | gem5 发起 | SystemC 发起 |
|---|---|---|
| Timing，异步请求与响应 | recvTimingReq → nb_transport_fw | nb_transport_fw → PEQ → sendTimingReq |
| Atomic，同步完成并返回时延 | recvAtomic → b_transport | b_transport → sendAtomic 或 sendAtomicBackdoor |
| Functional，调试读写 | recvFunctional → transport_dbg | transport_dbg → sendFunctional |
| 直接内存接口（DMI） | get_direct_mem_ptr 获取 DMI，包装成 MemBackdoor | 通过 gem5 backdoor 提供 DMI |

[TlmToGem5Bridge 初始化](../../../src/systemc/tlm_bridge/tlm_to_gem5.cc#L621) 根据 `system` 的内存模式注册非阻塞或阻塞回调。这里 Atomic 表示仿真访问模式。原子读改写操作另有 AtomicExtension。DMI 允许直接访问获授权的内存区间，使用方还要处理授权失效。

<details>
<summary>读请求迟迟没有完成时，下一步查哪里？</summary>

| 最后观察到的现象 | 下一处检查 |
|---|---|
| CPU 发了 MMIO，桥没收到 | XBar 接线、地址范围，以及访问是否实际到达这条总线 |
| 第一笔已接收，第二笔请求被拒绝 | `blockingRequest` 是否清空，目标方是否发送了 `END_REQ` 或 `BEGIN_RESP` |
| SystemC 已给出数据，CPU 仍在等 | pec 的调度时间、sendTimingResp 的返回值、recvRespRetry 是否到达 |
| DMA 收到 TLM_ACCEPTED，等不到 END_REQ | peq_cb 是否执行，pendingPacket 是否在等 gem5 的 recvReqRetry |
| DMA 第一笔有响应，后续响应受阻 | SystemC 是否结束前一笔响应，responseInProgress 是否清零 |

跟踪时同时记录 curTick()、地址、Packet 指针、payload 指针和 phase。连续多次读同一地址时，用指针对照 packetMap 和 TlmSenderState，就能区分各笔仍在途的请求。

</details>

## 9. 例子：CPU 启动 NPU，NPU 从主存读取输入

回到开头的双向架构图。假设启动寄存器为 `0x40000000`，状态寄存器为 `0x40000008`。NPU 收到启动命令后，先确认寄存器写入，再从 `0x80000000` 读取 64 B。输入到齐后，计算线程等待 10 ns，随后将状态寄存器的完成位设为 1。这里假设输入已对 DMA 可见，CPU 在完成位更新后才查询状态。

```mermaid
sequenceDiagram
    participant C as CPU
    participant X as XBar
    participant G as Gem5ToTlmBridge
    participant N as SystemC NPU
    participant T as TlmToGem5Bridge
    participant M as 主存
    C->>X: MMIO 写启动寄存器
    X->>G: WriteReq
    G->>N: TLM 写 1
    N-->>G: 写响应
    G-->>X: WriteResp
    X-->>C: 寄存器写入完成
    N->>T: DMA 读 64 B
    T->>X: ReadReq
    X->>M: 读取输入
    M-->>X: 返回 64 B
    X-->>T: ReadResp
    T-->>N: TLM 读响应
    Note over N: 等待 10 ns，然后更新完成位
    C->>X: MMIO 读状态寄存器
    X->>G: ReadReq
    G->>N: TLM 读
    N-->>G: 完成位为 1
    G-->>X: ReadResp
    X-->>C: 读到完成状态
```

图中省略了每笔事务内部的阶段握手。CPU 收到第一次写响应时，只能确定寄存器写入成功。DMA 读沿另一座桥独立完成，随后才开始计算。若输入数据在 100 ns 到齐，按[上一章的线程示例](02_systemc_scheduler.md)，完成位可在 110 ns 更新。CPU 看到它还要等最后一次 MMIO 读响应返回。

以上是设备行为推演。若要逐笔核对桥的收发、延迟和重试，可继续阅读[双桥实验指南](../../tlm_bridge_learning_path.md)。

[返回 Part 6 目录](README.md) · [返回学习导航](../README.md)
