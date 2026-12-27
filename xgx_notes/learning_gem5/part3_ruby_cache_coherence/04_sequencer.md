# 04 · Sequencer 如何管理未完成请求

[目录](README.md) · [上一章 · SLICC](03_slicc.md) · [Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc)

假设核 A 在第一次读返回前，又向同一缓存行提交一次读和一次写。CPU 提交了三个 Packet，L1 最初只看到一条请求。理解其中的数量差异，需要跟踪 Sequencer 的请求表。

## 接收、登记与发出

```mermaid
flowchart TD
    P["RubyPort 收到 Packet"] --> Q{"makeRequest 有空位？"}
    Q -->|否| R["BufferFull · 上游保留请求"]
    Q -->|是| I["insertRequest 按块地址登记"]
    I --> F{"该行的第一笔请求？"}
    F -->|是| S["issueRequest → mandatoryQueue"]
    F -->|否| A["Aliased · 排在同一行的队尾"]
    S --> Y["向 RubyPort 返回 Issued"]
    A --> Y
```

这张图只涵盖普通可缓存读写。[makeRequest](../../../src/mem/ruby/system/Sequencer.cc#L951) 先检查在途数量，再把 Packet 分类。`primary_type` 保存原访问语义，`secondary_type` 表示交给控制器的操作类型。普通读写的两种类型通常一致。

[insertRequest](../../../src/mem/ruby/system/Sequencer.cc#L308) 以行地址索引 `m_RequestTable`。每个队列元素保存 Packet、两种类型和发出周期。`m_outstanding_count` 按登记的请求计数，同一行可以占多个名额。L1 的 TBE 则跟踪一行的协议事务及其确认数。

[issueRequest](../../../src/mem/ruby/system/Sequencer.cc#L1090) 构造 RubyRequest，关联原始 Packet，按控制器给出的 mandatoryQueue 延迟入队。普通同地址请求已入表时，内部的 Aliased 会被转换成对外的 Issued。锁定读改写在入表前就可能返回 Aliased，调试时应检查返回位置。

## 用两读一写追踪请求表

假设行大小为 64 B，三个请求均在第一次回调前被接收，初始为 I，期间没有其他核竞争。

| 动作 | 行 0x1200 的队列 | L1 看见的请求 |
|---|---|---|
| 读 0x1200 | R1 | 发出 Load |
| 读 0x1208 | R1、R2 | 等待首笔读返回 |
| 写 0x1204 | R1、R2、W | 仍等待读返回 |
| readCallback | W | 先完成两次读，再发出 Store |
| writeCallback | 空 | 已取得写权限，完成 W |

[readCallback](../../../src/mem/ruby/system/Sequencer.cc#L598) 顺序处理可由本次数据满足的读。遇到写时，`processReadCallback` 重新发出该写并停止本次遍历。此时 X 为 S，L1 发 GetM 申请升级。即使 W 的地址落在刚返回的行内，读权限也不足以执行写。

### 把顺序改成读、写、读会怎样？

仍让三笔都在首次回调前入表，改为对同一字的 `R1 → W → R2`。初值为 0，W 要写入 1。假设都是普通读写，没有其他核访问。

- 首次读回调只能完成 R1，得到 0。遍历到 W 就要发起写请求。若跳过 W 顺便完成 R2，R2 就会读到旧值。
- 取得写权限后，写回调按队列顺序先把 1 写进 DataBlock，再从更新后的 DataBlock 满足 R2。R2 得到 1，无须单独发送 GetS。

两组例子都可以只向 L1 提交一次 Load 和一次 Store。判断一笔读看见哪个值，关键在于它处于写操作之前还是之后。这里的顺序指同一个 Sequencer 对同一行的登记顺序。

## 返回数据与重新接收请求

- [writeCallback](../../../src/mem/ruby/system/Sequencer.cc#L467) 在控制器授予写权限后处理队首及后续可满足的请求。
- [hitCallback](../../../src/mem/ruby/system/Sequencer.cc#L699) 按行内偏移和长度复制字节。普通读从 DataBlock 填入 Packet，普通写把 Packet 的数据写入 DataBlock。
- [RubyPort](../../../src/mem/ruby/system/RubyPort.cc#L617) 根据保存的端口信息返回响应。若先前因容量不足拒绝了请求，普通 CPU 端口会收到重试通知，由上游重新提交。RubyTester 的配置显式启用了 `no_retry_on_stall`。

## 请求长期未完成时查哪里

[Sequencer::wakeup](../../../src/mem/ruby/system/Sequencer.cc#L228) 按 `deadlock_threshold` 检查在途请求年龄。超时报告提供排查起点。先按块地址找到队首，再查 L1 是否已触发 Load 或 Store。若未触发，检查 [MessageBuffer](05_message_buffer.md) 的队首和唤醒时间。若已进入瞬态，检查所缺的数据、确认和发送方。
