# Part 3 · gem5 Ruby 的目录式 MSI 协议

两个核心都读过缓存行 X。现在核 0 要修改 X，什么时候可以写？

**核 0 的 L1 必须取得数据，并确认其他共享副本已失效。** 目录决定向谁发送失效请求，其他 L1 直接向核 0 的 L1 确认。理解这三个参与方，就能从源码追到一次写请求的完成点。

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

## 沿同一行 X 阅读源码

假设两核起初都没有 X，表中每一步都等上一笔事务结束后再开始。A、B 分别代表核 0、核 1 的 L1。

| 操作 | A | B | 目录 | 需要解释的现象 |
|---|---|---|---|---|
| 初始 | I | I | I | 内存有最新值 |
| A 读 | S | I | S | 谁把内存数据送给 A？ |
| B 读 | S | S | S | 目录怎样找到所有副本？ |
| A 写 | M | I | M | B 的确认比数据先到怎么办？ |
| B 再读 | S | S | S | A 修改的值如何同时到达 B 和内存？ |

## 阅读路线

| 章节 | 读完能做什么 |
|---|---|
| [基础 · 缓存行与读写权限](msi.md) | 从地址定位缓存行，判断哪些副本可以读写 |
| [第 1 章 · Ruby 与 SLICC](ruby_slicc.md) | 从一条消息找到触发的事件和动作 |
| [第 2 章 · L1 控制器](cache_controller.md) | 用事务表和确认计数判断写请求何时完成 |
| [第 3 章 · 目录控制器](directory_controller.md) | 判断数据来源，检查全部 18 条转换规则 |
| [第 4 章 · 构建与验证](config_and_run.md) | 运行 RubyTester，按块地址核对协议跟踪日志 |

读日志时用[事务时序与状态速查](gem5_MSI_guide.md)对照两端状态。排查消息延迟或队列阻塞时查[MessageBuffer 源码](ruby_message_source.md)。
