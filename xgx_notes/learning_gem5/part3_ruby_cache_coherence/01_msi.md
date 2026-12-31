# 01 · MSI 缓存一致性与状态转换

[Part 3 架构与阅读路线](README.md)

假设 X 初值为 0。核 A 和核 B 都缓存了 X，随后 A 把 X 写成 1。如果 B 还能直接读取自己的旧副本，它就会读到 0。目录式 MSI 用**按行管理的读写权限**解决这个问题。

本文以 gem5 Ruby 的教学版目录式 MSI 为例。先看 [权限与状态](#permissions)，再跟踪 [两核读写](#transactions) 和 [缓存替换](#replacement)。对照源码或日志时可直接查 [转换表与瞬态](#lookup)。

<a id="permissions"></a>

## 1. 一条缓存行有哪些权限？

MSI 取名自 Modified、Shared 和 Invalid 三种稳定状态。它按缓存行管理权限，同一缓存行的所有字节共用一份一致性状态。假设行大小为 64 B，地址 `0x12C4` 与 `0x12D0` 都属于块 `0x12C0`。调试时要用块地址串起两个核心的访问。

若两个核心反复写入该行内不同变量，独占权限仍会来回转移。这种现象称为**伪共享**（false sharing）。组、路与地址映射见 [Part 1 · Cache](../part1/cache.md)。

下表描述事务结束后**单个 L1** 的稳定状态。一次访问还可能经过若干等待消息的瞬态。

| 状态 | 本地读 | 本地写 | 其他 L1 的有效副本 |
|---|---|---|---|
| I · Invalid，无效 | 申请 GetS | 申请 GetM | 由目录确定 |
| S · Shared，共享 | 命中 | 申请 GetM 升级 | 可以有其他 S |
| M · Modified，已修改 | 命中 | 命中 | 无 |

同一行允许多个读者，或一个独占写者。只有一个 S 副本时，持有者仍须申请写权限。目录知道共享者数量，本地 L1 仅凭 S 无法判断其他副本是否存在。

可以用两个不变量检查一次权限交接是否正确。

- **单写者或多读者（SWMR）**。同一时刻，若某个 L1 可以写这一行，其他 L1 就不能读写它。这解释了为什么写请求者必须等所有其他共享者确认失效。
- **数据值不变量（Data-Value Invariant）**。每一轮读或写权限生效时，持有者看到的初值应当等于上一轮写权限结束时的最终值。若此前无人写过，就取初始值。这解释了为什么内存过期时必须从旧 Owner 取得最新数据。

**L1 和目录各有一套状态机。** 下文用 A、B 表示两个核各自的 L1，用 D 表示目录。CPU 向本地 L1 发出 Load 或 Store。目录根据记录发送消息，每个 L1 控制器收到事件后自行改变状态。

下表假设该行的相关事务均已完成。**目录进入稳定状态时，L1 可能还在等待消息。** 例如目录把 B 的 GetM 转发给 A 时就将 Owner 改为 B。转发尚未到达 A 时，A 仍为 M，B 仍在等数据。此时不能仅凭 Owner 字段判断谁已经可以写。

| 目录稳定状态 | 目录记录 | 谁能提供最新数据 |
|---|---|---|
| I | 没有有效的 L1 副本 | 内存 |
| S | 共享者集合 `Sharers` | 内存，所有共享副本与它一致 |
| M | 唯一持有者 `Owner` | Owner，内存可能过期 |

例如 A 为 I 只说明 A 不能直接读写 X。此时目录可能为 M，最新的 X 在 B 手中。判断数据来源时要看目录状态。

### 写回与写分配

写直达（write-through）把每次写操作传到下一级。写回（write-back）允许缓存暂存修改，等逐出或协议要求时再向下一级传送数据。脏（dirty）表示下一级副本可能过期，丢弃本地数据前必须保留最新值。

本例采用写回和写分配（write-allocate）。写未命中时，L1 先分配缓存行，再请求独占权限。M 持有者负责提供最新值。若另一核要读，持有者把数据分别送给读者和目录，由目录写回内存。若另一核要写，持有者可直接交接数据和写权限，内存仍可能过期。

## 2. 怎样读状态转换图？

沿着**同一个 L1** 的状态读图。本核读写会主动申请权限，其他核的请求则可能让本地副本降级或失效。图中每条箭头概括一次事务的结果，中间可能要等多条消息。

### 六种主要状态转换：主动申请与被动降级

先只看六条核心路径，不考虑缓存替换、自环和瞬态。观察对象始终是**同一个 L1 Cache Controller 中同一条缓存行**。

```mermaid
flowchart TB
    I["I · Invalid<br/>无有效副本"]
    S["S · Shared<br/>只读共享"]
    M["M · Modified<br/>独占读写"]
    I -->|"本核读未命中 · GetS"| S
    I -->|"本核写未命中 · GetM"| M
    S -->|"本核写升级 · GetM"| M
    M -->|"其他核读 · FwdGetS"| S
    M -->|"其他核写 · FwdGetM"| I
    S -->|"其他核写 · Inv"| I
    classDef invalid fill:#edf0f4,stroke:#838b99,color:#243040;
    classDef shared fill:#dcefff,stroke:#3984df,color:#173e68;
    classDef modified fill:#ddf5e8,stroke:#18a269,color:#14583c;
    class I invalid;
    class S shared;
    class M modified;
    linkStyle 0,1,2 stroke:#3984df,stroke-width:2px;
    linkStyle 3,4,5 stroke:#dc5656,stroke-width:2px;
```

蓝色箭头为本核主动申请权限，红色箭头为其他核请求引起的被动降级或失效。箭头表示事务完成后的稳定状态，并非一次时钟内完成的原子跳转。

### 转换关系与记忆规律

| 类型 | 本地状态转换 | 触发事件 | 权限变化与消息 |
|---|---|---|---|
| 主动 | I → S | 本核 Load（读未命中） | 无权限 → 共享读；发送 `GetS`，等待 Data |
| 主动 | I → M | 本核 Store（写未命中） | 无权限 → 独占读写；发送 `GetM`，等待数据及必要的 InvAck |
| 主动 | S → M | 本核 Store（写升级） | 共享读 → 独占读写；发送 `GetM`，教学版仍等待数据及必要的 InvAck |
| 被动 | M → S | 收到 `FwdGetS` | 独占读写 → 共享读；向读请求者与目录分别提供最新 Data |
| 被动 | M → I | 收到 `FwdGetM` | 独占读写 → 无权限；向写请求者交接最新 Data |
| 被动 | S → I | 收到 `Inv` | 共享读 → 无权限；向写请求者发送 `InvAck` |

**规律一：按权限强弱记住 I → S → M。** I 无有效访问权限，S 可以读，M 可以读写。本核访问权限不够，就主动申请更强权限：读申请 GetS，写申请 GetM。被动转换则使权限减弱：别人读时，旧 M 持有者保留自己的读权限；别人写时，其他有效副本必须失效。

**规律二：从两个核的角度看一次事务，主动和被动转换往往成对出现。**

| 初始状态（请求核 A / 其他核 B） | A 的主动转换 | B 的被动转换 | 最终状态（A / B） |
|---|---|---|---|
| I / M，A 读 | I → S | M → S | S / S |
| I / M，A 写 | I → M | M → I | M / I |
| I / S，A 写 | I → M | S → I | M / I |
| S / S，A 写 | S → M | S → I | M / I |

并非每次主动转换都有对应的被动转换。例如没有其他有效副本时 I → S 或 I → M 可以直接从内存获得数据；I / S 下 A 读也不需要 B 改变状态。合法稳定态中不能同时存在一个 M 副本和另一个 S 或 M 副本。

**规律三：区分命中、主动替换与目录协调。**

- 本地读命中：S → S、M → M；本地写命中：M → M，不需要为本次命中重新向目录申请权限。
- 主动缓存替换同样会让权限下降：S → I 发送 `PutS`，M → I 发送携带最新数据的 `PutM`，两者通常经过等待 `PutAck` 的瞬态。
- Directory 负责记录、协调和转发，不直接修改其他 L1 的状态位；各 L1 根据自己收到的事件执行转换。

**面试速记：** 本核读缺权限发 GetS，写缺权限发 GetM；别人读 M 降 S，别人写 M/S 变 I；自己逐出用 PutS/PutM。实际进入 M 前必须满足数据与失效确认条件。

### 完整稳定状态转换图

再把主动逐出和命中自环补回去，得到下面的完整稳定状态图。

```mermaid
stateDiagram-v2
    direction LR
    [*] --> I
    I --> S: 本核 Read Miss / GetS + Data
    I --> M: 本核 Write Miss / GetM + Data + 必要 Ack
    S --> M: 本核 Store / GetM + Data + 必要 Ack
    M --> S: 其他核 Read / FwdGetS
    M --> I: 其他核 Write / FwdGetM
    S --> I: 其他核 Write / Inv
    S --> I: 本核 Replacement / PutS + PutAck
    M --> I: 本核 Replacement / PutM + PutAck
    S --> S: 本核 Read Hit
    M --> M: 本核 Read/Write Hit
```

读图时先问本地权限是否够用。S 上读命中，M 上读写都命中，这三种情况无需联系目录。其余情况再看是谁触发了转换。

- `GetS` 请求可读副本，`GetM` 请求独占读写权限。目录把请求转给旧 Owner 时，旧 Owner 看到的事件是 `FwdGetS` 或 `FwdGetM`。
- `Inv` 要求共享者放弃副本。共享者用 `InvAck` 向写请求者确认。
- `PutS` 和 `PutM` 用于本地逐出，目录用 `PutAck` 确认。

<a id="transactions"></a>

## 3. 跟踪 X 从 0 变成 1 的过程

假设每一步都等上一笔事务结束后再开始。括号内是该副本的值，I 表示没有可用数据。

| 操作完成后 | A | B | 目录 | 内存 X |
|---|---|---|---|---|
| 初始 | I | I | I | 0 |
| A 读 X | S(0) | I | S，只有 A | 0 |
| B 读 X | S(0) | S(0) | S，A 和 B | 0 |
| A 写 X = 1 | M(1) | I | M，Owner 为 A | 仍为 0 |
| B 再读 X | S(1) | S(1) | S，A 和 B | 1 |

### 第一步 · 两次读未命中，分别发生 I → S

1. A 执行 Load，发现 X 为 I。它发出 `GetS`，进入 `IS_D`，表示目标是 S，正在等数据。
2. 目录从 I 进入 `S_m`，向内存读 X。收到 `MemData` 后，目录向 A 返回 `Data` 并进入 S。A 收到数据后从 `IS_D` 进入 S，读到 0。
3. B 也读 X。此时目录为 S，内存仍是最新的。目录走 `S → S_m → S`，把 B 加入共享者。B 同样走 `I → IS_D → S`。A 保持 S，无需参与。

### 第二步 · A 写入 1，A 从 S → M，B 从 S → I

A 已有 X 的值，但只有读权限。A 发出 `GetM` 后进入 `SM_AD`。目录从 S 进入 `M_m`，向内存取数，同时要求除 A 外的共享者失效。这里只有 B 需要确认。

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

B 收到 `Inv` 后释放副本，直接向 A 发送 `InvAck`。目录收到内存数据后进入 M，给 A 的 `Data` 中带有应收确认数 `Acks = 1`。**A 要同时拿到数据并收齐确认，才能写入 1。** 这样 B 就无法再用原来的 S 副本读到 0。

| A 先收到什么 | 第一次响应后的状态 | 第二次响应如何完成升级 |
|---|---|---|
| `Data` | 还缺 1 个确认，进入 `SM_A` | B 的确认触发 `LastInvAck`，进入 M |
| `InvAck` | 保持 `SM_AD`，确认计数从 0 减到 −1 | 收到数据时计算 1 + (−1) = 0，触发 `DataDirNoAcks`，直接进入 M |

因此 `DataDirNoAcks` 表示处理数据时已无确认待收。即使消息里写着 `Acks = 1`，也可能触发这个事件。若最初只有 A 持有 S，A 仍要发送 `GetM`，此时目录返回的确认数就是 0。详见 [L1 确认计数](06_cache_controller.md)。

### 第三步 · B 再读，B 从 I → S，A 从 M → S

B 的旧副本已经失效，只能再发 `GetS`。这次内存中的 0 已经过期，目录必须找 A 取数。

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

A 交出写权限后仍可保留读权限。发给 B 的那份数据让 B 读到 1，发给目录的那份让内存也更新为 1。可以在 [FwdGetS 的两个发送动作](../../../src/learning_gem5/part3/MSI-cache.sm#L814) 中核对这两个接收端。

### 分支 · 如果第三步改成 B 写入 2，B 从 I → M，A 从 M → I

回到 A 刚写完 1 的时刻。B 要独占这条行，A 必须连读权限也一起放弃。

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

B 接收包含 1 的整行，再执行 Store，把 X 改成 2。此时 A 为 I，B 为 M，内存仍为 0。目录更新 Owner 的时刻可能早于 B 收到数据的时刻。

### I → M 还有哪些路径？

写未命中的请求者先发 `GetM`，进入 `IM_AD`。接下来取决于目录收到请求时的状态。

| 目录初态 | 目录与其他 L1 的动作 | 请求者如何进入 M |
|---|---|---|
| I | 目录走 `I → M_m → M`，从内存取数 | 收到目录数据即可，无需失效任何副本 |
| S | 目录走 `S → M_m → M`，从内存取数，向所有共享者发送 `Inv` | 与上面的升级同样计数。数据先到且仍缺确认时进入 `IM_A`，最后一个确认到达后进入 M |
| M | 目录保持 M，向旧 Owner 转发请求并更新 Owner | 如上面的分支，旧 Owner 直接发来数据，触发 `DataOwner` |

### 并发推演 · A 和 B 同时从 S 发起 GetM

放宽本节开头的串行假设。A、B 都持有 S(0)，A 要写 1，B 要写 2。下面按源码推演一种可能的消息顺序，假设目录先处理 A 的 GetM，且 B 的失效确认先于目录数据到达 A。

| 事件处理后 | A | B | 目录 |
|---|---|---|---|
| 两个 L1 都已发出 GetM | SM_AD | SM_AD | S |
| 目录处理 A 的请求，向 B 发 Inv | SM_AD | SM_AD | M_m |
| B 收到 Inv，向 A 返回 InvAck | SM_AD | IM_AD | M_m |
| A 收到 InvAck，计数变为 −1 | SM_AD | IM_AD | M_m |
| 目录收到 MemData，向 A 发 Data | SM_AD | IM_AD | M，Owner 为 A |
| 目录处理 B 的请求，向 A 转发 GetM | SM_AD | IM_AD | M，Owner 为 B |
| A 收到目录数据，完成写 1 | M(1) | IM_AD | M，Owner 为 B |
| A 处理 FwdGetM，向 B 发出包含 1 的整行 | I | IM_AD | M，Owner 为 B |
| B 收到 DataOwner，完成写 2 | I | M(2) | M，Owner 为 B |

这里有两处等待，分别保证了请求顺序和数据交接。

1. **目录等内存读响应。** 在 [M_m](../../../src/learning_gem5/part3/MSI-dir.sm#L563) 中，目录暂缓处理 B 的 GetM。B 虽然因 Inv 失去读权限，但原请求仍然有效。
2. **A 等自己的写完成。** 若转发比目录数据先到，处于 [SM_AD 或 SM_A](../../../src/learning_gem5/part3/MSI-cache.sm#L789) 的 A 会暂缓处理 FwdGetM。等 A 写完 1，再把最新数据交给 B 并失效。B 只有收到这份数据才能写 2。

若目录先处理 B 的请求，在对称的消息顺序下，B 先写 2，A 后写 1。两个核同时发起请求，最终值取决于该行的写入顺序。

### 一次只写 4 B，为什么要取得整行？

假设 A 没有这条 64 B 的行，B 持有 M。B 刚把偏移 16～19 的 32 位整数改为 7，内存里对应位置仍是 0。现在 A 只想修改偏移 4～7。

1. A 申请 GetM。目录让 B 把最新的整行交给 A，B 转为 I。
2. A 取得整行后，Sequencer 只覆盖本次 Store 指定的四个字节，偏移 16～19 的值 7 得以保留。
3. 如果 A 直接拿旧内存行来改，随后整行写回时就会抹掉 B 的更新。

这个例子也说明伪共享的成本。如果两个变量分属两条行，两个核可以各自长期持有一条 M 行。放在同一行时，即使写入范围完全不重叠，交替写也会触发所有权转移。这里讨论的是同一行的权限，跨地址访问的先后约束还要看内存一致性模型。

<a id="replacement"></a>

## 4. 主动逐出也会回到 I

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
        Note over A: 释放 X，重试 Y
    else X 为 M 且 A 仍为 Owner
        A->>D: PutM 携带数据 · MI_A
        D->>M: 写回 X · MI_m
        par L1 等逐出确认
            D-->>A: PutAck
            Note over A: 释放 X，重试 Y
        and 目录等写回确认
            M-->>D: MemAck · 目录进入 I
        end
    end
```

对照前面的被动失效，B 收到 `Inv` 时可以立即释放 S 副本并发回确认。主动逐出时，L1 要等目录的 `PutAck` 才能复用缓存项。逐出 M 行还要随 `PutM` 交出最新数据，目录负责等内存的 `MemAck`。

PutS 删除的是 A 的共享记录。若还有其他共享者，目录保持 S。若 A 是最后一个共享者，目录回到 I。若等待 PutAck 时又遇到转发，按 [L1 逐出规则](06_cache_controller.md) 检查 `SI_A` 和 `II_A`。

| 确认 | 发送方 → 接收方 | 确认的操作 |
|---|---|---|
| InvAck | 被失效的 L1 → 写请求者 | 该副本已失效 |
| PutAck | 目录 → 逐出方 | 目录已处理释放请求 |
| MemAck | 内存侧 → 目录 | 内存写操作已确认 |

<a id="lookup"></a>

## 5. 转换表与瞬态速查

| 转换 | 本地触发条件 | 消息与瞬态 | 完成标志 |
|---|---|---|---|
| I → S | Load | 发 GetS，进入 IS_D | 收到目录或旧 Owner 的数据 |
| I → M | Store | 发 GetM，进入 IM_AD，可能经过 IM_A | 数据到齐且无待收确认 |
| S → M | Store | 发 GetM，进入 SM_AD，可能经过 SM_A | 数据到齐且无待收确认 |
| M → S | FwdGetS | 向请求者和目录各发一份 Data | 保留共享副本 |
| M → I | FwdGetM | 向请求者发送 Data | 释放缓存项 |
| S → I | Inv | 向请求者发送 InvAck | 释放缓存项 |
| S / M → I | Replacement | 发 PutS / PutM，分别进入 SI_A / MI_A | 收到 PutAck |

### 如何读瞬态名称？

以 L1 的 `IM_AD` 为例，前两个字母表示从 I 向 M 转换，后缀 D 表示等数据，A 表示需要跟踪确认。数据已到但确认还没收齐时就进入 `IM_A`。逐出时 `MI_A` 等的是 `PutAck`。目录另有命名规则，例如 `M_m` 等内存读响应，`MI_m` 等内存写确认。

```mermaid
stateDiagram-v2
    direction TB
    I --> IS_D: Load / GetS
    IS_D --> S: Data
    I --> IM_AD: Store / GetM
    IM_AD --> IM_A: DataDirAcks（仍待 Ack）
    IM_AD --> M: DataDirNoAcks 或 DataOwner
    IM_A --> M: LastInvAck
    S --> SM_AD: Store / GetM
    SM_AD --> SM_A: DataDirAcks（仍待 Ack）
    SM_AD --> M: DataDirNoAcks 或 DataOwner
    SM_A --> M: LastInvAck
    S --> SI_A: Replacement / PutS
    SI_A --> I: PutAck
    M --> MI_A: Replacement / PutM
    MI_A --> I: PutAck
```

图中展示常规路径。遇到并发请求时，等待中的 L1 也可能收到新的消息。

- `SM_AD + Inv → IM_AD`。升级期间收到失效请求，L1 放弃读权限并发送 InvAck。[这条转换](../../../src/learning_gem5/part3/MSI-cache.sm#L793) 保留缓存项和事务记录（TBE），继续等待原请求完成，无需重发 GetM。
- `MI_A + FwdGetS → SI_A`。逐出期间仍要向读者和目录提供数据，随后继续等待 `PutAck`。
- `MI_A + FwdGetM → II_A` 或 `SI_A + Inv → II_A`。本地权限已失效，原先的逐出确认仍要收完。

### 等待期间还能处理哪些本地请求？

下表列出事件到达 [L1 状态机](../../../src/learning_gem5/part3/MSI-cache.sm#L727) 后的处理方式。Sequencer 也可能在请求到达前限制同一行的并发访问。

| L1 瞬态 | Load | Store | Replacement |
|---|---|---|---|
| `IS_D` | 等待 | 等待 | 等待 |
| `IM_AD`、`IM_A` | 等待 | 等待 | 等待 |
| `SM_AD`、`SM_A` | 命中 | 等待 | 等待 |
| `MI_A`、`SI_A`、`II_A` | 等待 | 等待 | 等待 |

`SM_AD` 和 `IM_AD` 都在等写权限，但只有前者仍保留共享读权限。收到 `Inv` 从前者转入后者时，即使缓存项还在，后续 Load 也不能再命中。表中的“等待”对应 `stall`，控制器暂不取走这条消息，之后再尝试处理。

### 目录如何转换？

下图汇总 [目录状态机](../../../src/learning_gem5/part3/MSI-dir.sm#L463) 的主要路径，省略等待时的自环和并发逐出的部分分支。箭头标注目录收到的事件。

```mermaid
stateDiagram-v2
    direction LR
    [*] --> I
    I --> S_m: GetS
    S --> S_m: GetS
    S_m --> S: MemData
    I --> M_m: GetM
    S --> M_m: GetM
    M_m --> M: MemData
    M --> M: GetM
    M --> S_D: GetS
    S_D --> SS_m: Data
    SS_m --> S: MemAck
    S --> S: PutSNotLast
    S --> I: PutSLast
    M --> MI_m: PutMOwner
    MI_m --> I: MemAck
```

从 M 出发看两条转发路径。收到 GetS 后，目录要等旧 Owner 返回数据，再等内存写确认。收到 GetM 后，目录更新 Owner 并保持 M，数据由两个 L1 直接交接。

### 网络消息如何变成 L1 事件？

L1 的 [输入端口](../../../src/learning_gem5/part3/MSI-cache.sm#L317) 用 `peek` 查看消息，再用 `trigger` 触发事件。查 ProtocolTrace 时，可以按下表把事件对应回网络消息。表中的计数指处理当前消息前，事务记录（TBE）中的 `AcksOutstanding`。

| 收到的消息 | 判断条件 | L1 事件 |
|---|---|---|
| `GetS`、`GetM` | 从转发端口到达 | 分别为 `FwdGetS`、`FwdGetM` |
| `Data` | 来自另一个 L1 | `DataOwner` |
| `Data` | 来自目录，消息的 `Acks` 加上计数等于 0 | `DataDirNoAcks` |
| `Data` | 来自目录，消息的 `Acks` 加上计数大于 0 | `DataDirAcks` |
| `InvAck` | 计数等于 1 | `LastInvAck` |
| `InvAck` | 计数不等于 1，包括数据尚未到达时的零或负数 | `InvAck` |

因此第 3 节中即使 B 是唯一需要失效的共享者，它提前到达的确认也会在日志中显示为 `InvAck`。等目录数据到达，A 才知道确认已经收齐。

### 看到等待状态，下一步查谁？

先按块地址过滤日志，再区分控制器类型和编号。若只截取了一段日志，先排除仿真已经结束或调试输出提前停止。

| 日志最后停在 | 尚缺的条件 | 建议继续查 |
|---|---|---|
| L1 的 IS_D | 可读数据 | 目录收到 GetS 时是从内存取数还是转发给 Owner |
| L1 的 IM_AD、SM_AD | 写所需的数据，可能还有确认 | 目录的 MemData 或旧 Owner 的 FwdGetM，保留早到的 InvAck 记录 |
| L1 的 IM_A、SM_A | 剩余 InvAck | 哪些共享者处理过 Inv，确认是否到达写请求者 |
| 目录的 S_D | 旧 Owner 发给目录的 Data | 旧 Owner 是否执行 sendCacheDataToDir |
| 目录的 SS_m、MI_m | 内存写确认 | 写回是否发出，MemAck 是否返回 |
| L1 的 MI_A、SI_A、II_A | 目录的 PutAck | 逐出消息是否到达目录，返回的转发队列是否阻塞 |

## 6. 对照源码与实验

在 [L1 状态机](../../../src/learning_gem5/part3/MSI-cache.sm) 和 [目录状态机](../../../src/learning_gem5/part3/MSI-dir.sm) 中搜索 `transition(`，按当前状态、事件、下一状态读每条规则。再用 [ProtocolTrace 实验](09_protocol_trace.md) 检查升级时数据和确认的到达顺序。

- [gem5 — MSI Cache Transition Code](https://www.gem5.org/documentation/learning_gem5/part3/cache-transitions/)
- [gem5 — MSI Directory Implementation](https://www.gem5.org/documentation/learning_gem5/part3/directory/)
- [gem5 — MSI Actions (Get/Put)](https://www.gem5.org/documentation/learning_gem5/part3/cache-actions/)
- [gem5 — MSI State Declarations](https://www.gem5.org/documentation/learning_gem5/part3/cache-declarations/)

[返回 Part 3 阅读路线](README.md) · [下一章 · Ruby 架构](02_ruby_architecture.md)
