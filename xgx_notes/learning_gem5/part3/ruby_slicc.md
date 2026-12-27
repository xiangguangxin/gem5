# 第 1 章 · 从 Ruby 请求到 SLICC 状态转换

[Part 3 架构](README.md) · [上一章 · MSI 基础](msi.md)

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

一条消息在两端有不同的名字。目录发送 `Data`，L1 的 `response_in` 根据发送者和确认计数将其解码为 `DataDirNoAcks`。L1 填入数据，调用 `externalLoadHit`，释放事务表项。查源码时可沿 `in_port → trigger → transition → action` 逐步定位。

## 三条虚拟网络怎样分工

虚拟网络（vnet）按消息用途划分逻辑队列，共用底层交换节点和链路。`virtual_network` 指定编号，Python 里的 `ordered=True` 约束单个缓冲区的顺序。不同队列中的消息仍可先后交错。

| vnet | 发送队列 → 接收队列 | 消息与用途 |
|---|---|---|
| 0 请求 | `requestToDir` → `requestFromCache` | GetS 申请共享读，GetM 申请独占写，PutS 释放共享副本，PutM 携带脏数据释放独占副本 |
| 1 转发 | `forwardToCache` → `forwardFromDir` | 转发 GetS/GetM，发送失效请求 Inv 或逐出确认 PutAck |
| 2 响应 | `responseToCache` → `responseFromDirOrSibling` | 目录返回 Data |
| 2 响应 | `responseToDirOrSibling` → `responseFromCache` 或 `responseFromDirOrSibling` | L1 向目录或另一 L1 发送 Data，向请求者发送 InvAck |

若新请求因旧事务未完成而阻塞，独立的响应队列允许控制器继续接收旧事务所需的数据。L1 优先检查响应，再检查转发和本地请求。分析死锁还需检查缓冲容量、资源分配和具体转换规则。

## 练习 R2 · 区分消息字段与事件

在 `sendFwdGetM` 中，目录把原请求者保存在 `RequestMsg.Requestor`，把旧持有者写入 `Destination`。旧持有者收到的消息类型是 `GetM`，在转发端口触发 `FwdGetM` 事件。它向原请求者发送 `ResponseMsg`，以 `Sender` 标出自己。接收方据此识别 `DataOwner`。

下一章看 [L1 怎样判断写请求完成](cache_controller.md)。队列的就绪时间和唤醒机制见 [MessageBuffer 源码](ruby_message_source.md)。
