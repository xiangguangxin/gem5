# 10 · Ruby 面试复习：从请求链路到一致性协议

[目录](README.md) · [Ruby 架构](02_ruby_architecture.md) · [MSI 协议](01_msi.md)

面试中最有用的准备方式，是先沿一条缓存行讲完整个请求，再回答每个结构为什么存在。下面的问题以本仓库的**教学版目录式 MSI** 为例；具体消息、状态和缓存层级取决于所选协议与配置。

## 先能讲清这一条主线

```text
CPU Packet → Sequencer → mandatoryQueue → L1 控制器
                                      ├→ 本地命中：回调 Sequencer
                                      └→ 缺失/权限不足：Ruby 网络 → 目录/其他 L1/内存
                                                            ↓
                          Sequencer 回应 CPU ← L1 收齐数据和必要确认
```

回答时说出**谁发消息、谁保存状态、什么时候能继续**。尤其要区分：`mandatoryQueue` 中的请求出队、L1 收到数据、L1 取得写权限、CPU 收到响应，可能是不同的时刻。

## 常见问题与回答要点

| 面试问题 | 回答要点 | 延伸阅读 |
|---|---|---|
| Ruby 用来做什么？与 Classic 有什么区别？ | Ruby 用协议控制器、消息网络和可配置的缓存/目录结构模拟缓存层级与一致性；Classic 使用另一套缓存和互连模型。选择 Ruby 时，重点是协议状态、消息和互连行为。两者都连接 CPU 与内存，具体能力仍取决于配置。 | [02 · 架构](02_ruby_architecture.md) |
| 一次 CPU 读缺失如何走完？ | Sequencer 记录未完成 Packet，向本地 `mandatoryQueue` 送 `RubyRequest`；L1 触发 Load，分配缓存项和 TBE，发 GetS；目录找到数据来源并返回；L1 填数据、回调 Sequencer，后者回应 CPU。 | [03 · SLICC](03_slicc.md)、[04 · Sequencer](04_sequencer.md) |
| Sequencer、L1 控制器、目录控制器分别做什么？ | Sequencer 跟踪 CPU 请求并负责返回；L1 控制器按本地状态和输入消息执行协议；目录控制器根据目录项中的共享者/持有者协调权限和数据来源。 | [02 · 架构](02_ruby_architecture.md)、[07 · 目录](07_directory_controller.md) |
| `m_RequestTable`、缓存项 Entry、TBE 各存什么？ | 请求表按行关联尚待回应的 CPU Packet；Entry 保存缓存行数据与稳定/瞬态状态；TBE 保存进行中的协议事务，例如待收确认数和临时数据。不要把“CPU 请求数”当作“TBE 数”。 | [04 · Sequencer](04_sequencer.md)、[06 · L1](06_cache_controller.md) |
| I、S、M 和瞬态状态为何都需要？ | I/S/M 描述一行当前的有效性与读写权限；发出 GetS/GetM 后，数据或失效确认尚未到齐，需要瞬态状态和 TBE 记住“已经做了什么、还差什么”。 | [01 · MSI](01_msi.md)、[06 · L1](06_cache_controller.md) |
| `MessageBuffer` 怎样使消息被处理？ | `enqueue` 计算就绪时间并放入优先堆，安排 Consumer 唤醒；控制器用 `isReady`、`peek` 读队首，协议动作决定是否 `dequeue`。就绪时间不等于事务完成时间。 | [05 · MessageBuffer](05_message_buffer.md) |
| 三种消息存放位置有何区别？ | `m_prio_heap` 是正常待处理消息；`m_stall_msg_map` 保存按地址移出堆、等待显式重新分析的消息；`m_deferred_msg_map` 保存尚未正式入队的消息。 | [05 · MessageBuffer](05_message_buffer.md) |
| VNet 是什么，为什么分请求、转发、响应？ | VNet 是 Ruby 网络的逻辑消息类别。教学 MSI 用 0/1/2 分别承载请求、转发、响应；分开的输入队列让控制器有机会先处理解除等待所需的消息。`mandatoryQueue` 是本地队列，不属于网络 VNet。 | [03 · SLICC](03_slicc.md)、[05 · MessageBuffer](05_message_buffer.md) |
| 缓冲区满或消息卡住时怎么定位？ | 先找发送队列和接收队列，再查槽位、就绪时间、Consumer 唤醒与出队速率；若已经被控制器读取，再查当前状态、TBE、缺少的数据或确认。协议 `stall` 不等于 `MessageBuffer::stallMessage`。 | [05 · MessageBuffer](05_message_buffer.md)、[09 · 协议跟踪](09_protocol_trace.md) |

## 手推一道综合题：A、B 已共享，A 要写 X

初始时 A、B 的 X 都是 **S**，目录知道两者是共享者。现在 A 的 CPU 提交写请求。按教学 MSI 的实现，可这样讲：

1. Sequencer 保存 A 的 CPU Packet，并向 A 的 L1 提交 `RubyRequest`。L1 在 S 状态没有写权限，发出 GetM，并用瞬态状态/TBE 等待后续消息。此时本地输入消息可以出队，但 CPU 写请求仍未完成。
2. 目录依据共享者集合，向 B 发送 Inv，并为 A 准备数据。B 收到 Inv 后使自己的 X 失效，向 A 发送 InvAck。请求、转发、响应消息分别沿配置好的 VNet 传递。
3. A 必须取得数据并收齐要求的确认，才能进入 M、修改缓存行并通过 Sequencer 回应 CPU。InvAck 和 Data 可能以不同先后到达，TBE 中的进度记录让 A 能等待缺少的条件。
4. 此时最新数据在 A 的 M 状态缓存行里，主存不一定已经更新。若 B 随后读 X，目录会根据持有者信息找到 A，由协议安排数据和权限转移。

这个例子适合追问：为什么 B 的确认发给 A？A 收到确认后为什么还可能不能写？目录如何知道谁有副本？A 的 `mandatoryQueue` 已经空了，为什么 Sequencer 的请求表还没空？逐个回答时分别看消息字段、TBE、目录项和 Sequencer 请求表。

## 复习时检查自己能否说清

- 不看图，画出 CPU、Sequencer、L1、Ruby 网络、目录、内存之间的请求与回调方向。
- 给出一条消息的“入队、就绪、唤醒、读取、出队”过程，并解释为什么出队不等于 CPU 完成。
- 手推两核对同一行的“读、读、写、再读”，标出 L1 和目录的状态、数据来源与确认接收者。
- 遇到请求不返回时，依次定位 Sequencer 请求表、MessageBuffer、L1 瞬态/TBE 和目录状态。

对应的源码入口已分散列在 [01～09 各章](README.md)；复习时优先用源码中的队列名、事件名和状态名支撑回答。
