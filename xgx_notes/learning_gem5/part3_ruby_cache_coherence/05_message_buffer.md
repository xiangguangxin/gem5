# 05 · 源码专题 · MessageBuffer 如何调度消息

[目录](README.md) · [上一章 · Sequencer](04_sequencer.md) · [协议消息和虚拟网络](03_slicc.md) · [L1 控制器](06_cache_controller.md)

调试一条迟迟没有完成的请求时，先区分三个时刻。消息进入缓冲区后要等到就绪时间。消费者被唤醒后要检查端口和资源。控制器取走消息后，事务可能还要等待其他响应。

## 从 CPU 请求到控制器唤醒

```mermaid
flowchart TD
    P["CPU Packet"] --> S["Sequencer · issueRequest"]
    S -->|RubyRequest| B["mandatoryQueue · enqueue"]
    B --> H["消息堆 · 记录就绪时间"]
    B --> E["Consumer · scheduleEventAbsolute"]
    E --> W["时钟边界 · wakeup"]
    W --> I["mandatory_in · isReady / peek"]
    H --> I
    I --> T["trigger · 选择状态转换"]
    T -->|可处理| D["执行动作，按规则出队"]
    T -->|stall| R["保留队首，等待后续事件"]
```

`Message` 保存公共时间信息，`MsgPtr` 是消息的共享指针。`MessageBuffer` 保存指针并管理顺序和容量。`Consumer` 负责预约唤醒。SLICC 生成的控制器为输入队列设置消费者，网络也会消费控制器的输出队列。

### 实际读写的数据在哪里

`RubyRequest` 记录物理地址、块地址、访问类型、大小以及关联的 `Packet`。`GetS` 和 `GetM` 用 `RequestMsg` 表达整行的权限请求。返回的 `ResponseMsg` 可以携带整行数据。普通 CPU 访问只读写行内对应的字节。

| 操作 | 请求提交时 | 控制器具备完成条件后 |
|---|---|---|
| 读 / 取指 | 已知地址、大小和类型，但尚未取得读结果；RubyRequest 关联用于该访问的 Packet | 控制器调用 readCallback 并提供缓存 DataBlk，Sequencer 取出行内相应字节填入 Packet，再回应 CPU |
| 普通写 | 原始写 Packet 已携带待写数据，RubyRequest 记录访问并关联 Packet | 控制器取得写权限后调用 writeCallback，Sequencer 将 Packet 中的待写字节更新到缓存 DataBlock，再完成响应 |

可在 `Sequencer::hitCallback` 中核对字节偏移和长度。功能访问（functional）还可能检查在途消息。本协议的 `RequestMsg::functionalRead` 返回 false，`ResponseMsg` 仅在类型为 Data 时尝试读取。两类消息的功能写都调用 `testAndWrite`。

## 入队时间如何变成处理机会

SLICC 的 `enqueue(request_out, RequestMsg, 1)` 表示一个控制器周期。代码生成器通过 `cyclesToTicks` 换算成 Tick。普通路径按 `current_time + delta` 计算最早就绪时间。启用随机化后，需查看实际的到达时间计算分支。

1. `enqueue` 调用 `setLastEnqueueTime(arrival_time)`，给消息分配队内序号，放入 `m_prio_heap`。
2. `scheduleEventAbsolute` 把唤醒时间向上对齐到消费者的时钟边界，加入 `m_wakeup_ticks`。如果新时间更早，消费者会重新安排事件。
3. `processCurrentEvent` 移除本次唤醒时间，调用 `wakeup`，再调度下一次唤醒。

例如，消息在 Tick 100 入队，延迟为 20 Tick。Tick 110 时队列已有消息，但队首尚未就绪。Tick 120 时若达到出队速率上限，消费者仍需等待。

## 查看与移除消息

| 接口 | 调试时的含义 |
|---|---|
| `isEmpty()` | 只检查正常堆，阻塞表和延迟入队表可能仍有消息 |
| `readyTime()` | 队首最早就绪时间，空队列返回 MaxTick |
| `isReady(t)` | 同时检查队首、时间和出队速率限制 |
| `peek() / peekMsgPtr()` | 查看队首，保留消息 |
| `dequeue(t)` | 移除就绪消息，更新统计，执行出队回调，返回累计延迟 |

`m_prio_heap` 先按最早就绪时间排序，同一时间再按队内序号排序。普通路径下，`ordered=True` 要求新消息的到达时间不早于前一条。违反约束会触发 FIFO 顺序错误。不同缓冲区各自排序，因此 Data 和 InvAck 仍可能乱序到达。

## 背压与阻塞恢复

发送方通过 `areNSlotsAvailable(n, t)` 检查容量。`m_max_size == 0` 表示不限容量。有限容量下，正常堆和阻塞表都占用槽位。新入队立即占用空间，同一周期释放的槽位可能下一周期才对发送方可见。只看 `getSize` 容易高估可用空间。

| 情况 | 消息在哪里 | 如何再次处理 |
|---|---|---|
| 协议 action 中的 stall | 在教学 MSI 的相应路径中不弹出当前输入消息 | 等其他输入事件或资源变化带来后续处理机会 |
| recycle(current_time, latency) | 仍在正常堆里，更新就绪时间并重新排堆 | 安排未来唤醒，届时重新检查 |
| stallMessage(addr, current_time) | 从正常堆移到 m_stall_msg_map[addr] | 接收方之后显式调用 reanalyzeMessages / reanalyzeAllMessages |
| deferEnqueueingMessage(addr, msg) | 存在 m_deferred_msg_map，尚未正式 enqueue | 调用方必须之后调用 enqueueDeferredMessages，才进入正常队列 |

教学 MSI 的 `stall` 可直接从转换规则中识别。其余三项是 MessageBuffer 提供的通用机制。`stallMessage` 调用 `dequeue(current_time, false)` 时仍可能触发出队回调。排查时要继续查阻塞表和恢复调用点。

## 队首一直不动，控制器怎么继续工作？

设 A 已发 GetM，处于 `IM_AD`。目录随后把 B 的 GetM 转给 A，转发比 A 等待的 Data 更早到达。对照 [L1 转换](../../../src/learning_gem5/part3/MSI-cache.sm#L739) 逐步观察两个输入队列。

| 处理机会 | forward_in 队首 | response_in 队首 | A 的动作 |
|---|---|---|---|
| 转发先到 | FwdGetM | 空 | 暂停转发，消息留在原队列 |
| 目录数据就绪 | 仍是 FwdGetM | Data，无待收确认 | 先处理响应，完成自己的写，进入 M |
| 再次扫描 | 仍是 FwdGetM | 空 | 把更新后的数据给 B，弹出转发，进入 I |

表中每行表示一次处理机会，多次扫描可以发生在同一周期。若把两类消息塞进只能查看队首的同一个 FIFO，后面的 Data 就可能被前面的转发挡住，而转发恰好又要等 Data。分开队列让解除等待的消息有机会先被处理。

## 源码索引


| 文件 | 重点看什么 |
|---|---|
| [Message.hh](../../../src/mem/ruby/slicc_interface/Message.hh) | Message 基类、MsgPtr、时间字段、消息比较运算符 |
| [RubyRequest.hh](../../../src/mem/ruby/slicc_interface/RubyRequest.hh) | CPU 本地访存请求的地址、类型、大小和关联 Packet |
| [MSI-msg.sm](../../../src/learning_gem5/part3/MSI-msg.sm) | RequestMsg / ResponseMsg 的协议字段及 functional 方法 |
| [MessageBuffer.py](../../../src/mem/ruby/network/MessageBuffer.py) | ordered、buffer_size、randomization、max_dequeue_rate 等配置参数 |
| [MessageBuffer.hh](../../../src/mem/ruby/network/MessageBuffer.hh) | 公开接口、正常消息堆、阻塞表和延迟入队表 |
| [MessageBuffer.cc](../../../src/mem/ruby/network/MessageBuffer.cc) | enqueue、isReady、dequeue、容量检查和阻塞恢复的实际逻辑 |
| [Consumer.hh](../../../src/mem/ruby/common/Consumer.hh)、[Consumer.cc](../../../src/mem/ruby/common/Consumer.cc) | EventFunctionWrapper、时钟对齐、schedule / reschedule 与 wakeup |
| [Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc) | issueRequest 创建 RubyRequest 并提交 mandatoryQueue |
| [MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm) | in_port 读取消息、sendGetS 等动作入队、pop 动作出队 |
| [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm) | 对端目录如何收请求、生成响应和转发消息 |
| [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) | 创建 MessageBuffer 并将协议队列接入 Ruby 网络 |
| [EnqueueStatementAST.py](../../../src/mem/slicc/ast/EnqueueStatementAST.py) | SLICC enqueue 怎样转换为 C++ MessageBuffer 调用 |
| [StateMachine.py](../../../src/mem/slicc/symbols/StateMachine.py) | 生成控制器、为输入队列设置 Consumer，以及生成处理逻辑 |

下一章跟踪 [L1 如何取得写权限](06_cache_controller.md)。
