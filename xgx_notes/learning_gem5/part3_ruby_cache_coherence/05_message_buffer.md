# 05 · 源码专题 · MessageBuffer：消息如何排队、就绪与被消费

[目录](README.md) · [上一章 · Sequencer](04_sequencer.md) · [协议消息和虚拟网络](03_slicc.md) · [L1 控制器](06_cache_controller.md)

`MessageBuffer` 是 Ruby 中传递**消息指针**的缓冲区。发送方调用 `enqueue`，给消息一个最早可处理的时间；缓冲区在该时间唤醒消费者；消费者检查队首、执行协议动作，并决定何时 `dequeue`。它既用于 Sequencer 到 L1 控制器的本地 `mandatoryQueue`，也用于控制器和 Ruby 网络之间的收发队列。

先区分三种“等待”：消息尚未到就绪时间，消息已就绪但协议条件暂不允许处理，消息已出队而整个缓存一致性事务尚未完成。`MessageBuffer` 主要管理前两者涉及的排队与唤醒；事务进度由控制器状态、TBE 等结构记录。

## 一条消息的完整路径

以教学 MSI 的 CPU 请求为例。`mandatoryQueue` 保存的是 `RubyRequest`，不是 `SequencerRequest`；后者保存在 Sequencer 的请求表中，用于跟踪等待回复的 CPU 请求。

```text
CPU Packet
  └─ Sequencer：记录未完成请求，构造 RubyRequest
       └─ mandatoryQueue.enqueue(RubyRequest, 当前 Tick, 延迟, ...)
            ├─ 计算 arrival_time，放入 m_prio_heap
            └─ 通知 Consumer：scheduleEventAbsolute(arrival_time)
                 └─ 对齐 L1 控制器时钟边沿，安排 wakeup 事件
                      └─ mandatory_in.isReady(clockEdge())
                           └─ peek 读取队首 → trigger 协议转换
                                └─ 可处理时执行动作，popMandatoryQueue 调用 dequeue
```

1. **入队。** `enqueue` 计算消息最早可出队的 `arrival_time`。普通情况下是 `current_time + delta`；开启随机化时按随机分支计算。这里 `delta` 的单位是 Tick，SLICC 的 `enqueue(..., 1)` 则先把一个控制器周期换算为 Tick。
2. **排队与预约。** 缓冲区把 `MsgPtr` 放进 `m_prio_heap`，再调用 `m_consumer->scheduleEventAbsolute(arrival_time)`。消费者把时间向上对齐到自己的时钟边沿，在 gem5 EventQueue 安排事件；到时调用控制器的 `wakeup()`。
3. **检查与读取。** `isReady(t)` 要求正常队列非空、队首就绪时间不晚于 `t`，且该周期未用尽出队速率。`peek()` 只读队首，不移除消息。
4. **协议处理。** 教学 MSI 的 `mandatory_in` 根据 `RubyRequest.Type` 触发 Load、Store 等转换。转换中的 `popMandatoryQueue` 才调用 `dequeue(clockEdge())`。出队只说明本次输入处理完毕；CPU 请求可能还在等待数据或权限。

例如在 Tick 100 入队、延迟 20 Tick，消息最早在 Tick 120 可处理。如果 L1 控制器的下一个时钟边沿晚于 120，实际 `wakeup()` 会更晚。`arrival_time` 不是事务完成时间，也不保证控制器一定在这次唤醒中弹出消息。

## 内部数据结构：消息究竟放在哪里

`Message` 是消息基类，包含就绪时间和队内序号等信息；`MsgPtr` 是 `std::shared_ptr<Message>`。`MessageBuffer` 存的是这些指针，不会把 `RubyRequest` 转成另一种队列节点类型。

| 成员 | C++ 类型 | 用途 |
|---|---|---|
| `m_prio_heap` | `std::vector<MsgPtr>` | 正常等待处理的消息。以堆操作维护队首；先比较最早就绪时间，相同时间再比较队内序号。`peek`、`dequeue` 和 `isReady` 都针对这里。 |
| `m_stall_msg_map` | `std::map<Addr, std::list<MsgPtr>>` | 从正常堆移出、按地址阻塞的消息。显式调用 `reanalyzeMessages` 或 `reanalyzeAllMessages` 后才重新进入堆。 |
| `m_deferred_msg_map` | `std::unordered_map<Addr, std::vector<MsgPtr>>` | 暂缓**入队**的消息。调用 `enqueueDeferredMessages` 才真正执行 `enqueue`。 |
| `m_consumer` | `Consumer*` | 接收唤醒通知的控制器或网络组件；消息不存放在这里。 |
| `m_max_size`、`m_stall_map_size` | 容量和计数 | 有限容量时，正常堆与阻塞表中的消息一起占槽；暂缓入队的消息尚未占正式队列槽位。 |
| `m_last_arrival_time`、`m_msg_counter` | 时间和序号 | 用于有序检查、同时间消息排序；其他计数成员记录每周期入队、出队和容量可见性。 |

```text
deferEnqueueingMessage ──→ m_deferred_msg_map[地址]
                               │ enqueueDeferredMessages
                               ▼
enqueue ─────────────────→ m_prio_heap ──→ peek / dequeue
                               │  ▲
                  stallMessage │  │ reanalyzeMessages
                               ▼  │
                         m_stall_msg_map[地址]
```

`std::vector` 在这里被当作**优先堆**使用，并非按插入顺序遍历的普通数组。队首是最早可处理的消息。`isEmpty()` 只检查这个堆，不能据此断言另外两张表也为空。

## 时间、顺序和容量

| 配置或接口 | 实际含义 |
|---|---|
| `ordered=True` | 要求后入队消息的就绪时间不早于前一条；违反约束通常触发 FIFO 顺序错误。相同时间再按队内序号排序。它只约束**单个缓冲区**。 |
| `randomization` | 可插入随机延迟。随机分支可能忽略传入的 `delta`；有序队列仍按自己的到达时间顺序安排消息。 |
| `buffer_size=0` | 无限容量；正值是有限槽数。发送方可用 `areNSlotsAvailable(n, t)` 检查是否能放入 `n` 条消息。 |
| `max_dequeue_rate=0` | 不设每周期出队上限；正值限制同一周期的出队数。达到上限且队首已就绪时，`isReady` 会安排下一周期再唤醒。 |
| `readyTime()` | 返回正常堆队首的就绪 Tick；堆为空时返回 `MaxTick`。 |

有限容量不能只用当前 `m_prio_heap.size()` 推断：阻塞表也占槽，本周期 `enqueue` 立即占用容量，`dequeue` 释放的容量要到下一周期才对容量检查可见。判断能否发送时应使用 `areNSlotsAvailable`。

`recycle(t, latency)` 把当前队首留在正常堆，改为未来就绪并重新排堆；`stallMessage(addr, t)` 把队首移入按地址索引的阻塞表，**不会自动安排恢复事件**，控制器需要显式 `reanalyze`。`deferEnqueueingMessage` 甚至还没正式入队；若调用方不再执行 `enqueueDeferredMessages`，消费者就看不到消息。

## 在教学 MSI 中怎么用

Python 配置创建队列，SLICC 声明端口和消息类型，生成的 C++ 控制器把输入队列的 Consumer 设为自己。读这三处即可把配置、协议和运行时行为连起来。

| 队列 | 连接与用法 |
|---|---|
| `mandatoryQueue` | Sequencer → L1 的本地队列，不经过 Ruby 网络。`issueRequest` 入队 `RubyRequest`，L1 的 `mandatory_in` 检查、读取，`popMandatoryQueue` 出队。 |
| `requestToDir` | L1 → 网络 → 目录，请求 VNet 0。`request_out` 用 SLICC `enqueue` 发出 `RequestMsg`，网络随后消费。 |
| `forwardFromDir` | 网络 → L1，转发 VNet 1。`forward_in` 从输入缓冲区读取转发请求。 |
| `responseFromDirOrSibling` | 网络 → L1，响应 VNet 2。`response_in` 读取响应消息。 |

VNet 是网络给消息分类的逻辑通道；每个 `MessageBuffer` 仍有自己的堆和时序。`mandatoryQueue` 是本地入口，不属于这三个网络 VNet。输出队列的消费者可以是网络组件，因此并非所有队列的 `wakeup()` 都落在 L1 控制器上。

教学 MSI 的 `peek(..., block_on="LineAddress")` 和转换规则中的 `stall` 要结合生成代码理解。协议 `stall` 可能使输入消息保留在当前队列；不能仅看到 `stall` 就断定调用了 `MessageBuffer::stallMessage`。排查请求卡住时，先看消息在哪个队列、是否就绪，再看控制器状态和动作是否允许出队。

## 源码阅读顺序

1. [MessageBuffer.hh](../../../src/mem/ruby/network/MessageBuffer.hh)、[MessageBuffer.cc](../../../src/mem/ruby/network/MessageBuffer.cc)：成员，以及入队、就绪、出队、容量和阻塞恢复。
2. [Message.hh](../../../src/mem/ruby/slicc_interface/Message.hh)、[MessageBuffer.py](../../../src/mem/ruby/network/MessageBuffer.py)：消息比较规则和配置参数。
3. [Consumer.cc](../../../src/mem/ruby/common/Consumer.cc)：时钟对齐、事件安排和 `wakeup()`。
4. [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py)、[Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc)、[MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm)：创建队列、请求入队、端口检查和出队。
5. [StateMachine.py](../../../src/mem/slicc/symbols/StateMachine.py)、[EnqueueStatementAST.py](../../../src/mem/slicc/ast/EnqueueStatementAST.py)：SLICC 生成 Consumer 连接和 `enqueue` 调用。

下一章跟踪 [L1 如何取得写权限](06_cache_controller.md)。
