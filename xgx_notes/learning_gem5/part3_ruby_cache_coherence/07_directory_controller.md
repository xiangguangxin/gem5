# 07 · 目录控制器如何选择数据来源

[目录](README.md) · [上一章 · L1 控制器](06_cache_controller.md) · [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm)

处理 X 的请求时，目录先确定谁持有最新值，再决定联系内存还是其他 L1。目录可以先登记下一位持有者。请求者何时真正取得写权限，由它自己的 L1 根据数据和确认判断。

## 目录项记录哪些信息

[DirectoryMemory](../../../src/mem/ruby/structures/DirectoryMemory.hh) 按块地址管理目录项。每项包含 `DirState`、`Sharers` 和 `Owner`。后两个字段都用 `NetDest` 表示，可直接用作消息目的地。目录稳定在 M 时，Owner 集合恰有一个成员。

与 L1 的 [TBE](06_cache_controller.md) 不同，这个教学版目录控制器**没有单独的事务表**：等待内存数据、旧 Owner 数据或写回确认时，进度体现在同一目录项的瞬态 `DirState` 中。目录项按需分配；即使尚未分配，`getState` 也把该行视为 I。

| 目录状态 | 副本记录 | 最新数据来源 | 内存侧 AccessPermission |
|---|---|---|---|
| I | 两个集合均空 | 内存 | Read_Write |
| S | 共享者在 Sharers 中，Owner 为空 | 内存 | Read_Only |
| M | 唯一 Owner，Sharers 为空 | Owner | Invalid |

目录状态从缓存副本的角度命名，`AccessPermission` 描述功能访问可如何使用内存副本。M 时内存可能过期，因此标为 Invalid。可在 [setState](../../../src/learning_gem5/part3/MSI-dir.sm#L160) 查看 I 和 M 的集合断言。

| 等待状态 | 目录在等什么 | 收到后 |
|---|---|---|
| `S_m` | 内存读返回 `MemData` | 向读请求者发 Data，进入 S |
| `M_m` | 内存读返回 `MemData` | 向写请求者发 Data，进入 M |
| `S_D` | 旧 Owner 发给目录的 Data | 向内存写回，进入 `SS_m` |
| `SS_m` | 内存写回的 `MemAck` | 进入 S |
| `MI_m` | Owner 逐出写回的 `MemAck` | 进入 I |

这些状态说明目录侧还缺什么；请求者 L1 是否已经完成，要另看它是否收齐数据和确认。

## 读请求如何取回数据

```mermaid
flowchart TD
    G["收到 GetS"] --> Q{"目录状态"}
    Q -->|I 或 S| R["读内存，登记请求者 · S_m"]
    R -->|MemData| A["向请求者发 Data · S"]
    Q -->|M| F["转发给旧 Owner · S_D"]
    F --> B["旧 Owner 向请求者发 Data"]
    F -->|旧 Owner 同时向目录发 Data| W["写回内存 · SS_m"]
    W -->|MemAck| E["内存已更新 · S"]
```

在 M 收到 GetS 时，目录先用旧 Owner 作为转发目标，再把请求者和旧 Owner 加入 Sharers，清空 Owner。此时请求者可以直接从旧 Owner 得到数据。目录还要等自己的那份数据和内存写确认，期间同一行的新 GetS/GetM 暂停。

### B 已拿到数据，为什么目录还要等 MemAck？

A 持有 M，X 的最新值为 1，内存还是 0。B 读 X 后，A 降为 S。此时假设第三个核 C 也要读 X。

- 在 `S_D`，目录仍等 A 发给自己的那份 Data。即使 B 已经收到另一份，目录也不能保证内存里有 1。
- 在 `SS_m`，目录已提交写回，仍在等 MemAck。若此时直接按稳定 S 的规则读内存，就依赖尚未确认完成的写回。
- 收到 MemAck 后，目录进入 S，才可按共享读路径处理 C 的 GetS。

因此 B 完成读与目录恢复服务有各自的条件。目录在 `S_D` 和 `SS_m` 都会暂停 C 的 GetS；收到内存确认、回到 S 后才能继续处理。具体转换见文末速查表。

## 写请求如何排除其他副本

| 初态 | 目录处理 GetM 的动作 | 请求者接下来等什么 |
|---|---|---|
| I | 读内存，先登记请求者为 Owner，进入 `M_m` | 目录返回数据 |
| S | 读内存，从 Sharers 移除请求者，向其余成员发 Inv，先登记请求者为 Owner，进入 `M_m` | 目录数据和所有失效确认 |
| M | 向旧 Owner 转发 GetM，再把 Owner 记录改为请求者，保持 M | 旧 Owner 直接传来的数据 |

**Owner 记录先更新，不等于请求者已取得写权限。** 例如 S→`M_m` 时，其他共享副本还可能有效；请求者 L1 要等数据及所需失效确认，才可真正写入。

S 路径的动作顺序决定了确认计数。移除请求者可以避免它向自己发送失效请求。`MemData` 到达后，`sendDataToReq` 读取剩余共享者数量，填入 `Acks`，随后 `clearSharers` 清空集合。若提前清空，请求者可能在其他副本仍有效时开始写入。[发送数据的实现](../../../src/learning_gem5/part3/MSI-dir.sm#L403)

## 竞争示例 · 两个 GetM 先后到达

假设目录起初为 I，先处理 A 的 GetM，再收到 B 的 GetM。

1. 目录登记 A，进入 `M_m`。B 的请求留在请求队列中。
2. `memQueue_in` 收到内存数据。目录向 A 发送 Data，进入 M。
3. 目录处理 B 的请求，向 A 转发 GetM，并把 Owner 改为 B。
4. 如果转发先于数据到达 A，A 在 `IM_AD` 暂停该转发。响应端口仍可接收 Data。A 完成本地写后处理转发，把最新数据交给 B，自身进入 I。

两次等待发生在不同控制器。目录等内存，A 等自己的数据。排查停顿时，先确定哪个控制器还有未满足的条件。

## 逐出与迟到的写回

`request_in` 按当前目录项解码消息。PutS 根据共享者数量分成 `PutSLast` 和 `PutSNotLast`。PutM 根据发送者是否仍在 Owner 集合中分成 `PutMOwner` 和 `PutMNonOwner`。

当前 Owner 逐出时，目录发起内存写、清除 Owner 并发送 PutAck，进入 `MI_m`。收到 MemAck 后才回到 I。若所有权已经转移，旧 Owner 的 PutM 可能迟到。目录确认释放，避免用旧数据覆盖新值。

## 源码问题 · 核对两端的完成点

对照目录的 S→`M_m`、`M_m`→M 转换和 [L1 确认计数](06_cache_controller.md)。目录进入 M 时，若请求者仍缺一条确认，它会停在 `IM_A` 或 `SM_A`。只有最后一条确认到达后，L1 才能向 Sequencer 报告写完成。

## 附录 · 18 条转换规则速查

下表按[源码声明顺序](../../../src/learning_gem5/part3/MSI-dir.sm#L463)排列。状态不变时仍可能发送消息或修改集合。`stall` 保留队首，其余规则在处理后弹出对应输入。

| # | 当前状态 | 事件 | 下一状态 | 关键 Action / 意义 |
|---|---|---|---|---|
| 1 | I、S | GetS | S_m | `sendMemRead`、`addReqToSharers`；等待内存读数据 |
| 2 | I | PutSNotLast、PutSLast、PutMNonOwner | I（不变） | `sendPutAck`；确认迟到或非 Owner 释放 |
| 3 | S_m | MemData | S | `sendDataToReq`；向请求者返回数据 |
| 4 | I | GetM | M_m | `sendMemRead`、`setOwner`；等待内存数据 |
| 5 | M_m | MemData | M | `sendDataToReq`、`clearSharers` |
| 6 | S | GetM | M_m | `sendMemRead`、`removeReqFromSharers`、`sendInvToSharers`、`setOwner` |
| 7 | S、S_D、SS_m、S_m | PutSNotLast、PutMNonOwner | 原状态（不变） | 移除 Sharer、发送 PutAck |
| 8 | S | PutSLast | I | 移除最后一个 Sharer、发送 PutAck |
| 9 | M | GetS | S_D | `sendFwdGetS`、新请求者和旧 Owner 进入 Sharers、清除 Owner |
| 10 | M | GetM | M（不变） | `sendFwdGetM`、`clearOwner`、`setOwner`；转移 Owner 记录 |
| 11 | M、M_m、MI_m | PutSNotLast、PutSLast、PutMNonOwner | 原状态（不变） | 发送 PutAck，忽略不需要的数据写回 |
| 12 | M | PutMOwner | MI_m | `sendDataToMem`、`clearOwner`、`sendPutAck` |
| 13 | MI_m | MemAck | I | 内存写回确认，结束释放事务 |
| 14 | S_D | GetS、GetM | S_D（不变） | `stall`，等待旧 Owner 数据 |
| 15 | S_D | PutSLast | S_D（不变） | 移除 Sharer、发送 PutAck |
| 16 | S_D | Data | SS_m | `sendRespDataToMem`，把 Owner 返回的数据写入内存 |
| 17 | SS_m | MemAck | S | 完成写回，进入共享稳定态 |
| 18 | MI_m、SS_m、S_m、M_m | GetS、GetM | 原状态（不变） | `stall`，避免等待内存阶段再处理竞争请求 |

下一章介绍 [构建与 ProtocolTrace 采集](08_config_and_run.md)。
