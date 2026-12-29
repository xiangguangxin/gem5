# 06 · L1 控制器如何取得写权限

[目录](README.md) · [上一章 · MessageBuffer](05_message_buffer.md) · [MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm)

A、B 都持有 X 的共享副本。A 发起 Store，虽然本地已有数据，仍需等待 B 失效。跟踪 A 的控制器时，要同时看**缓存行状态、未完成事务和输入队列**。

## 控制器内的数据与控制路径

```mermaid
flowchart TB
    R["response_in · 数据与确认"] --> F["按块地址查状态，按事件选择转换"]
    P["forward_in · 转发与失效"] --> F
    Q["mandatory_in · 本地请求"] --> F
    F <--> C["CacheMemory · Entry"]
    F <--> T["TBEs · 未完成事务"]
    F --> O["request_out · 发往目录"]
    F --> D["response_out · 发往目录或其他 L1"]
    F --> S["Sequencer · 读写完成回调"]
```

| 对象 | 保存什么 | 何时查 |
|---|---|---|
| [CacheMemory](../../../src/mem/ruby/structures/CacheMemory.hh) | 各组各路的缓存项和替换信息 | 查找、分配和选择牺牲行 |
| [Entry](../../../src/learning_gem5/part3/MSI-cache.sm#L155) | 该行的 `CacheState` 和 `DataBlk` | 命中、填充或向其他核提供数据 |
| [TBETable](../../../src/mem/ruby/structures/TBETable.hh) | 按块地址索引的事务表项（Transaction Buffer Entry，TBE） | 未命中或升级期间跟踪瞬态和 `AcksOutstanding` |

`getState` 先查有效的 TBE，再查缓存项，两者都缺失时返回 I。逐出路径直接保留缓存项等待确认，因此不能假定每个瞬态都有 TBE。

## 三个输入端口如何选择事件

1. [response_in](../../../src/learning_gem5/part3/MSI-cache.sm#L319) 根据 `Sender` 区分目录和其他 L1 的数据，再结合计数区分普通确认和最后一条确认。
2. [forward_in](../../../src/learning_gem5/part3/MSI-cache.sm#L382) 把目录的请求解码为 `FwdGetS`、`FwdGetM`、`Inv` 或 `PutAck`。
3. [mandatory_in](../../../src/learning_gem5/part3/MSI-cache.sm#L409) 处理本地读写。若目标行缺失且目标组已满，先对牺牲行触发 `Replacement`。原请求留在队首，等位置释放后重试。

本地读在 S、M、`SM_AD`、`SM_A` 都能命中。升级期间仍保留共享读权限。写命中要求 M。命中动作 `loadHit` 和 `storeHit` 分别调用 Sequencer 的 `readCallback` 和 `writeCallback`。

识别出事件不等于马上能执行转换。转换要先通过资源检查：例如分配 TBE 需要空位，发送消息需要输出 `MessageBuffer` 有槽位。若资源不足，控制器本次不会完成这条转换，输入消息仍需留待后续处理。排查停顿时，先确认消息已就绪，再检查当前状态、TBE 和输出队列容量。

## 写未命中与共享升级

在 I 写入时，控制器分配缓存项和 TBE，发送 `GetM`，进入 `IM_AD`。从 S 升级时复用已有缓存项，只分配 TBE，发送同样的请求，进入 `SM_AD`。本实现的升级也要等数据响应。

```mermaid
stateDiagram-v2
    I --> IM_AD : Store
    S --> SM_AD : Store
    SM_AD --> IM_AD : Inv
    IM_AD --> IM_A : DataDirAcks
    SM_AD --> SM_A : DataDirAcks
    IM_A --> M : LastInvAck
    SM_A --> M : LastInvAck
    IM_AD --> M : DataDirNoAcks 或 DataOwner
    SM_AD --> M : DataDirNoAcks 或 DataOwner
```

`_AD` 表示数据尚未到达，可能还需失效确认。`_A` 表示数据已填入，只差确认。若 A 在 `SM_AD` 收到竞争者的 `Inv`，它先向对方确认失效，再转入 `IM_AD` 继续等待自己的写请求。

**写请求何时完成？** 对这两条 GetM 路径，L1 必须收到数据，且所需的 `InvAck` 已全部到齐。若数据已到但还缺确认，就停在 `IM_A` 或 `SM_A`；条件满足后，`externalStoreHit` 调用 Sequencer 的 `writeCallback`，由 Sequencer 完成 CPU 请求。`mandatoryQueue` 先前出队并不代表写入完成。

## 为什么确认计数会变成负数

目录在 `Data.Acks` 中给出需要收到的确认总数。其他 L1 直接向请求者发 `InvAck`。两条路径延迟不同，控制器必须处理任意到达顺序。

假设只有 B 需要失效，TBE 的 `AcksOutstanding` 初值为 0。

| 顺序 | 第一条消息 | 第二条消息 | 完成条件 |
|---|---|---|---|
| 数据先到 | Data 携带 1，`storeAcks` 写入 1，进入 `SM_A` | B 的确认到达时计数为 1，触发 `LastInvAck` | 释放 TBE，进入 M |
| 确认先到 | `decrAcks` 将计数减为 −1，保持 `SM_AD` | Data 携带 1，合计 1 + (−1) = 0，触发 `DataDirNoAcks` | 填入数据，释放 TBE，进入 M |

`DataDirNoAcks` 表示**此刻剩余确认数为零**。若数据来自旧持有者，则走 `DataOwner`。完成写未命中或升级的动作是 `externalStoreHit`，它调用 `writeCallback`。对照[响应解码](../../../src/learning_gem5/part3/MSI-cache.sm#L319)和[写转换](../../../src/learning_gem5/part3/MSI-cache.sm#L743)可以看到，最后一条确认直接结束事务。

推广到 B、C 两个共享者时，若 B 的确认先到，计数变化为 `0 → −1 → 1 → 0`：目录数据携带 `Acks=2`，与已提前收到的一条确认相加后还差 1；C 的确认是最后一条。[响应端口](../../../src/learning_gem5/part3/MSI-cache.sm#L343)在减法前看到计数为 1，就触发 `LastInvAck`。负数的绝对值表示数据到来前已收到的确认数。

## 逐出期间为什么还不能释放缓存项

发出 `PutS` 或 `PutM` 时，目录可能已经转发了其他核的请求。L1 必须能处理这些在途消息，直到收到 `PutAck` 才释放缓存项。

| 等待状态 | 期间收到的事件 | 动作与下一状态 |
|---|---|---|
| `MI_A` | FwdGetS | 向请求者和目录分别发送数据，进入 `SI_A` |
| `MI_A` | FwdGetM | 只向请求者发送数据，进入 `II_A` |
| `SI_A` | Inv | 向请求者发送 InvAck，进入 `II_A` |
| `MI_A / SI_A / II_A` | PutAck | 释放缓存项，进入 I |

这些状态下，本地 Load、Store 和 Replacement 都执行 `stall`。协议保留当前输入，其他端口仍可处理解除等待所需的响应。

## 源码问题 · 区分两种失效

比较 [S 收到 Inv](../../../src/learning_gem5/part3/MSI-cache.sm#L782) 与 [M 收到 FwdGetM](../../../src/learning_gem5/part3/MSI-cache.sm#L820)。两者都进入 I，前者发送确认，后者发送最新数据。下一章从[目录控制器](07_directory_controller.md)看它为何选择不同的消息。
