# 02 · Ruby 系统架构与请求路径

[目录](README.md) · [上一章 · MSI 基础](01_msi.md)

## 双核系统架构

下图对应 [simple_ruby.py](../../../configs/learning_gem5/part3/simple_ruby.py) 和 [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) 的 timing 访问路径。实线表示请求或数据通路，虚线表示 L1 完成访问后的回调。

```mermaid
flowchart TB
    C0[CPU 0] <--> Q0[RubySequencer 0]
    C1[CPU 1] <--> Q1[RubySequencer 1]
    Q0 -->|mandatoryQueue| L0["L1 控制器 0 · CacheMemory / TBEs"]
    Q1 -->|mandatoryQueue| L1["L1 控制器 1 · CacheMemory / TBEs"]
    L0 -.->|callback| Q0
    L1 -.->|callback| Q1
    L0 <--> N["SimpleNetwork · 请求 / 转发 / 响应"]
    L1 <--> N
    N <--> D["目录控制器 · DirectoryMemory"]
    D -->|requestToMemory| M["MemCtrl · DDR3"]
    M -->|responseFromMemory| D
```

每个 L1 保存本核的数据副本。目录按块地址记录共享者集合 `Sharers` 和独占持有者 `Owner`。两个 L1 可以经网络直接交换数据和确认。图中将三个交换节点及其链路合并为一个网络节点。

## 跟踪一次普通 CPU 读

从 [MyCacheSystem.setup](../../../configs/learning_gem5/part3/msi_caches.py#L54) 开始，把 Python 连接关系和 C++ 调用对应起来。这里讨论可缓存的 timing 请求。

| 边界 | 从哪里进入 | 发生了什么 |
|---|---|---|
| CPU → Ruby | [connectCpuPorts](../../../src/mem/ruby/system/Sequencer.py#L109) | CPU 请求端口接到 Sequencer 的 `in_ports` |
| 端口 → 请求表 | [MemResponsePort::recvTimingReq](../../../src/mem/ruby/system/RubyPort.cc#L249) | 保存响应返回路径，调用 `owner.makeRequest(pkt)` |
| 请求表 → L1 | [issueRequest](../../../src/mem/ruby/system/Sequencer.cc#L1090) | 构造 RubyRequest，放入该 L1 的 mandatoryQueue |
| L1 → 网络 | [sendGetS](../../../src/learning_gem5/part3/MSI-cache.sm) | 若读未命中，构造 RequestMsg，指定目录为目的地 |
| 网络 → 目录 | [request_in](../../../src/learning_gem5/part3/MSI-dir.sm#L243) | 读取队首，按目录状态选择内存或旧持有者 |
| L1 → CPU | [readCallback](../../../src/mem/ruby/system/Sequencer.cc#L598) | 从缓存行中取出所需字节，沿原端口返回响应 |

RubySequencer 继承 RubyPort 的端口逻辑。图中 CPU 和 Sequencer 之间的一条边包含收请求与回响应两个方向。若 L1 在 S 或 M 命中，控制器可直接回调，跳过目录和网络。

## 同一条 Load，为什么有时看不到网络消息？

设 A 连续读 X 两次，第二次在第一次完成后发出，中间没有失效或替换。沿路径找两次访问的分叉点：

| 观察位置 | 第一次读，A 为 I，目录为 I | 第二次读，A 为 S |
|---|---|---|
| Sequencer | 登记 Packet，发 RubyRequest | 同样登记并发 RubyRequest |
| L1 的 mandatory_in | 触发 Load，分配缓存项和 TBE | 触发 Load，已有可读副本 |
| 网络和目录 | GetS 到目录，目录读内存并回 Data | 无需访问目录 |
| L1 回调 | 数据到达后执行 externalLoadHit | 在本次转换中执行 loadHit |

两个动作最终都调用 `readCallback`。若日志里有 Load 和完成回调，却没有 GetS，先看 Load 的起始状态。若连第二个 Load 都没有，检查第二笔是否在首笔回调前已被 [Sequencer 合并处理](04_sequencer.md)。

## 哪些操作跨越了仿真时间

```mermaid
sequenceDiagram
    participant P as CPU 端口
    participant S as Sequencer
    participant Q as MessageBuffer
    participant E as gem5 事件队列
    participant L as L1 控制器
    P->>S: recvTimingReq → makeRequest
    S->>Q: enqueue
    Q->>E: Consumer 预约唤醒
    S-->>P: 已接收
    E->>L: wakeup
    L->>Q: isReady 和 peek
    Note over L: 命中即可处理，未命中需等响应
    L->>S: readCallback
    S-->>P: 返回读结果
```

`recvTimingReq` 返回成功只表示 Ruby 接手了请求。`enqueue` 设置消息最早就绪时间，消费者在时钟边界获得处理机会。测量 CPU 看到的延迟还要覆盖回调和响应端口调度。

## 对照配置检查三类连接

- **本地队列**。mandatoryQueue 连接 Sequencer 与本核 L1。它不占用虚拟网络。
- **网络队列**。每个控制器通过 SimpleExtLink 接入独立 Switch，交换节点之间用有向 SimpleIntLink 全互连。L1 之间传送 Data 或 InvAck 也会使用这些链路。
- **内存端口**。目录的 `memory` 接到内存控制器。`requestToMemory` 和 `responseFromMemory` 在目录侧衔接协议与内存。系统加载程序时使用的 `system_port` 另接 RubyPortProxy。

下一章用 [SLICC](03_slicc.md) 找到决定消息去向的状态转换。
