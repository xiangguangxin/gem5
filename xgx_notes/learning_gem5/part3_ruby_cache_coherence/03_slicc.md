# 03 · 从 Ruby 请求到 SLICC 状态转换

[目录](README.md) · [上一章 · Ruby 架构](02_ruby_architecture.md)

Ruby 负责模拟内存系统。SLICC 是描述一致性协议的领域专用语言及其编译工具。构建时，SLICC 把协议描述转换成 C++ 控制器。运行时，Python 配置创建控制器实例，连接队列、网络和内存。

## 从构建入口找到运行对象

| 文件 | 阅读入口 |
|---|---|
| [MSI.slicc](../../../src/learning_gem5/part3/MSI.slicc) | 查看协议名和包含的文件 |
| [MSI-msg.sm](../../../src/learning_gem5/part3/MSI-msg.sm) | 查消息类型、发送者、目的地和数据字段 |
| [MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm) | 从 CPU 请求查 L1 事件和回调 |
| [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm) | 从目录项查转发目标和内存操作 |
| [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) | 对照同名 MessageBuffer，确认收发端口 |

## 从一次冷读理解状态机

A 第一次读 X，且其他核也没有副本。Sequencer 跟踪 CPU 的请求，把 `RubyRequest` 放入本地 `mandatoryQueue`。L1 的 `mandatory_in` 检查队首，找到可用缓存位置后触发 `Load`。

```slicc
transition(I, Load, IS_D) {
    allocateCacheBlock;
    allocateTBE;
    sendGetS;
    popMandatoryQueue;
}
```

读 `transition` 时依次看当前状态、输入事件和下一状态。这里 L1 从 I 进入 `IS_D`，等待共享数据。它先预留缓存行和事务表项，再发送 `GetS`，最后移除本地请求。此时 Sequencer 仍在等待回调。

```mermaid
sequenceDiagram
    participant Q as Sequencer A
    participant A as L1 A
    participant D as 目录
    participant M as 内存
    Q->>A: RubyRequest
    A->>D: GetS · I → IS_D
    D->>M: 读 X · I → S_m
    M-->>D: MemData
    D-->>A: Data · S_m → S
    A-->>Q: readCallback · IS_D → S
```

一条消息在两端有不同的名字。目录发送 `Data`，L1 的 `response_in` 根据发送者和确认计数将其解码为 `DataDirNoAcks`。L1 先填入数据，再释放事务表项，然后通过 `externalLoadHit` 回调 Sequencer，最后弹出响应消息。查源码时可沿 `in_port → trigger → transition → action` 逐步定位。

## 三条虚拟网络怎样分工

虚拟网络（vnet）按消息用途划分逻辑队列，共用底层交换节点和链路。`virtual_network` 指定编号，Python 里的 `ordered=True` 约束单个缓冲区的顺序。不同队列中的消息仍可先后交错。

| vnet | 发送队列 → 接收队列 | 消息与用途 |
|---|---|---|
| 0 请求 | `requestToDir` → `requestFromCache` | GetS 申请共享读，GetM 申请独占写，PutS 释放共享副本，PutM 携带脏数据释放独占副本 |
| 1 转发 | `forwardToCache` → `forwardFromDir` | 转发 GetS/GetM，发送失效请求 Inv 或逐出确认 PutAck |
| 2 响应 | `responseToCache` → `responseFromDirOrSibling` | 目录返回 Data |
| 2 响应 | `responseToDirOrSibling` → `responseFromCache` 或 `responseFromDirOrSibling` | L1 向目录或另一 L1 发送 Data，向请求者发送 InvAck |

若新请求因旧事务未完成而阻塞，独立的响应队列允许控制器继续接收旧事务所需的数据。L1 优先检查响应，再检查转发和本地请求。分析死锁还需检查缓冲容量、资源分配和具体转换规则。

## 源码问题 · 区分消息字段与事件

在 `sendFwdGetM` 中，目录把原请求者保存在 `RequestMsg.Requestor`，把旧持有者写入 `Destination`。旧持有者收到的消息类型是 `GetM`，在转发端口触发 `FwdGetM` 事件。它向原请求者发送 `ResponseMsg`，以 `Sender` 标出自己。接收方据此识别 `DataOwner`。

### 跟着一条 Inv 找到确认的接收者

A 与 B 都是共享者，A 要写。为什么 B 收到目录发来的 Inv，却把确认交给 A？沿两个动作查看字段的赋值：

| 动作 | 读取的字段 | 发出的消息 |
|---|---|---|
| 目录 [sendInvToSharers](../../../src/learning_gem5/part3/MSI-dir.sm#L365) | GetM 的 Requestor 是 A，剩余 Sharers 为 {B} | Inv 的 Requestor 为 A，Destination 为 {B} |
| B 的 [sendInvAcktoReq](../../../src/learning_gem5/part3/MSI-cache.sm#L554) | Inv 的 Requestor 是 A | InvAck 的 Sender 为 B，Destination 为 {A} |

`Destination` 决定当前消息送去哪，`Requestor` 保留发起这笔事务的身份。目录负责算出应收几条确认，A 的 TBE 负责记录还差几条。查找确认的消费位置时，从 A 的 `response_in` 开始。

## 从协议文件生成 C++

在仓库根目录运行独立编译器即可检查生成代码。完整构建由 [SConscript](../../../src/mem/ruby/protocol/SConscript) 调用同一套编译器，并注册生成的 SimObject。

```bash
python3 util/slicc -C build/part3_slicc src/learning_gem5/part3/MSI.slicc
rg -n 'L1Cache_Event_Load|doTransitionWorker' build/part3_slicc/MSI/L1Cache_Transitions.cc
```

```mermaid
flowchart LR
    P["MSI.slicc 和 .sm 文件"] --> A["解析器 · AST"]
    A --> T["符号表与状态机"]
    T --> W["Wakeup.cc · 端口扫描"]
    T --> C["Transitions.cc · 转换分派"]
    T --> F["Controller.cc · 动作"]
    T --> M["消息类与 SimObject 定义"]
```

| SLICC 声明 | 在生成目录 MSI/ 中查什么 |
|---|---|
| `machine` | `MSI_L1Cache_Controller.py` 的参数和 `L1Cache_Controller.hh` 的成员 |
| `state_declaration`、`enumeration` | `L1Cache_State.hh`、`L1Cache_Event.hh` 中的枚举 |
| `structure` | `L1Cache_Entry.hh`、`L1Cache_TBE.hh` 和 `RequestMsg.hh` 的字段 |
| `in_port`、`peek`、`trigger` | `L1Cache_Wakeup.cc` 的就绪检查、类型转换与 doTransition 调用 |
| `transition`、`stall` | `L1Cache_Transitions.cc` 中按状态和事件选择的分支 |
| `action`、`out_port`、`enqueue` | `L1Cache_Controller.cc` 中使用实际队列指针的动作方法 |

### 对照冷读分支

这是当前仓库生成的 `L1Cache_Transitions.cc` 片段，与前面的 `transition(I, Load, IS_D)` 对应。

```cpp
  case HASH_FUN(L1Cache_State_I, L1Cache_Event_Load):
    next_state = L1Cache_State_IS_D; m_curTransitionNextState = next_state;
    if (!(*m_requestToDir_ptr).areNSlotsAvailable(1, clockEdge()))
        return TransitionResult_ResourceStall;
    allocateCacheBlock(m_tbe_ptr, m_cache_entry_ptr, addr);
    allocateTBE(m_tbe_ptr, m_cache_entry_ptr, addr);
    sendGetS(m_tbe_ptr, m_cache_entry_ptr, addr);
    popMandatoryQueue(m_tbe_ptr, m_cache_entry_ptr, addr);
    return TransitionResult_Valid;
```

第一行把状态与事件映射到同一分支。接着先记下候选状态 IS_D，再检查发往目录的队列是否能容纳一条消息。检查通过后，四个动作才依次执行。`doTransition` 收到 Valid 后调用 `setState` 和 `setAccessPermission` 提交状态与权限。

### 一次唤醒可以处理多少条消息

[生成器](../../../src/mem/slicc/symbols/StateMachine.py#L1558)在 `wakeup` 里生成循环。L1 按响应、转发、本地请求的顺序扫描。目录依次检查内存响应、L1 响应和 L1 请求。检查到就绪消息后，`trigger` 发起转换。

| 转换结果 | 当前输入 | 接下来发生什么 |
|---|---|---|
| Valid | 按动作决定是否弹出 | 成功计数加一，重新从首端口扫描 |
| ResourceStall | 资源检查失败，保留输入 | 预约下一周期重试，继续检查其他端口 |
| ProtocolStall | 该状态下执行 stall，保留输入 | 预约下一周期重试，其他端口可能先解除等待 |

默认 `transitions_per_cycle` 为 32，达到上限后增加 `fullyBusyCycles`，下一周期继续。该上限限制一次唤醒中成功的转换数。一笔未命中通常跨越多次转换。[控制器参数](../../../src/mem/ruby/slicc_interface/Controller.py#L58)

下一章回到请求起点，查看 [Sequencer 如何管理未完成请求](04_sequencer.md)。
