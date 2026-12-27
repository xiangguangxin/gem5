# A01 · 事务速查 · 从一条缓存行看两端状态

[系统架构](02_ruby_architecture.md) · [L1 转换](06_cache_controller.md) · [目录转换](07_directory_controller.md) · [实验日志](09_protocol_trace.md)

先用块地址筛选日志，再区分控制器编号。下表从同一个 L1 的角度列出稳定状态变化。图中的 A、B 是两个 L1，D 是目录。箭头表示消息依赖，实际到达顺序取决于延迟。

## 按 L1 的起点和终点查事件

| 转换 | 本地触发条件 | 消息与瞬态 | 完成标志 |
|---|---|---|---|
| I → S | Load | 发 GetS，进入 IS_D | 收到目录或旧 Owner 的数据 |
| I → M | Store | 发 GetM，进入 IM_AD，可能经过 IM_A | 数据到齐且无待收确认 |
| S → M | Store | 发 GetM，进入 SM_AD，可能经过 SM_A | 数据到齐且无待收确认 |
| M → S | FwdGetS | 向请求者和目录各发一份 Data | 保留共享副本 |
| M → I | FwdGetM | 向请求者发送 Data | 释放缓存项 |
| S → I | Inv | 向请求者发送 InvAck | 释放缓存项 |
| S / M → I | Replacement | 发 PutS / PutM，分别进入 SI_A / MI_A | 收到 PutAck |

## A 写 X，B 失效

```mermaid
sequenceDiagram
    participant A as A · S
    participant D as 目录 · S
    participant B as B · S
    participant M as 内存
    A->>D: GetM · A 进入 SM_AD
    D->>M: 读 X
    D->>B: Inv · Requestor 为 A
    par 失效路径
        B-->>A: InvAck · B 进入 I
    and 数据路径
        M-->>D: MemData
        D-->>A: Data · Acks = 1
    end
    Note over A: 两条路径均已完成，进入 M
```

两种到达顺序的计数变化见 [L1 确认计数](06_cache_controller.md)。

## B 再读 X，A 降级

```mermaid
sequenceDiagram
    participant B as B · I
    participant D as 目录 · M
    participant A as A · M
    participant M as 内存
    B->>D: GetS
    D->>A: 转发 GetS · 目录进入 S_D
    A-->>B: Data · B 从 IS_D 进入 S
    A-->>D: Data · A 降级为 S
    D->>M: 写回 X · 目录进入 SS_m
    M-->>D: MemAck · 目录进入 S
```

B 的读完成依赖 A 发给它的数据。目录恢复共享稳定态还要等内存确认。日志中两端进入 S 的时间可以不同。

## 如果 B 改为写 X

这条路径也从 A 为 M、B 为 I 开始。目录直接转移所有权。

```mermaid
sequenceDiagram
    participant B as B · I
    participant D as 目录 · M
    participant A as A · M
    B->>D: GetM · B 进入 IM_AD
    D->>A: 转发 GetM
    Note over D: Owner 从 A 改为 B，保持 M
    A-->>B: Data · A 进入 I
    Note over B: DataOwner 触发 IM_AD → M
```

对比上图，B 获得独占权限后，内存允许继续保留旧值。此路径省去了向目录发送数据和写回内存的步骤。

## 逐出 X，给另一行腾出空间

假设新请求访问 Y，Y 的目标组已满，替换策略选中 X。追踪日志时要同时关注 X 和 Y 两个地址。

```mermaid
sequenceDiagram
    participant A as L1 A
    participant D as 目录
    participant M as 内存
    Note over A: Y 等待空位，先逐出 X
    alt X 为 S
        A->>D: PutS · SI_A
        D-->>A: PutAck
    else X 为 M 且 A 仍为 Owner
        A->>D: PutM 携带数据 · MI_A
        D->>M: 写回 X · MI_m
        D-->>A: PutAck
        M-->>D: MemAck · 目录进入 I
    end
    Note over A: 收到 PutAck 即可释放 X，重试 Y
```

PutS 删除的是 A 的共享记录。若还有其他共享者，目录保持 S。若 A 是最后一个共享者，目录回到 I。若等待 PutAck 时又遇到转发，按 [L1 逐出规则](06_cache_controller.md) 检查 `SI_A` 和 `II_A`。

| 确认 | 发送方 → 接收方 | 确认的操作 |
|---|---|---|
| InvAck | 被失效的 L1 → 写请求者 | 该副本已失效 |
| PutAck | 目录 → 逐出方 | 目录已处理释放请求 |
| MemAck | 内存侧 → 目录 | 内存写操作已确认 |

## 看到等待状态，下一步查谁？

| 日志最后停在 | 尚缺的条件 | 建议继续查 |
|---|---|---|
| L1 的 IS_D | 可读数据 | 目录收到 GetS 时是从内存取数还是转发给 Owner |
| L1 的 IM_AD、SM_AD | 写所需的数据，可能还有确认 | 目录的 MemData 或旧 Owner 的 FwdGetM，保留早到的 InvAck 记录 |
| L1 的 IM_A、SM_A | 剩余 InvAck | 哪些共享者处理过 Inv，确认是否到达写请求者 |
| 目录的 S_D | 旧 Owner 发给目录的 Data | 旧 Owner 是否执行 sendCacheDataToDir |
| 目录的 SS_m、MI_m | 内存写确认 | 写回是否发出，MemAck 是否返回 |
| L1 的 MI_A、SI_A、II_A | 目录的 PutAck | 逐出消息是否到达目录，返回的转发队列是否阻塞 |

先按块地址过滤，再按控制器类型和编号区分同名状态。若只截取了一段日志，先排除仿真已经结束或调试输出提前停止。

[返回 Part 3 阅读路线](README.md)
