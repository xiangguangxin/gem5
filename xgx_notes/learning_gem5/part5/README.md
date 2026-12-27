# Part 5 · Garnet 与片上网络

本部分专门记录 Garnet 的概念、官方资料导读、源码分析与网络实验。建议先完成 [Part 3 的 Ruby/MSI 学习](../README.md#一致性研究分支)，再从消息传输路径开始学习。

## 阅读顺序

初读按 **01 → 02 → 03 → 04 → 05** 走一遍消息路径。读到 02 时先跟踪教学 MSI 的 SimpleNetwork，进入 03 后再换到 Garnet。**06** 用于回顾与性能推导，**07** 供对照官网时查阅。

| 章节 | 文档 | 读完能回答什么 |
|---|---|---|
| 01 | [Garnet 官方文档导读与源码地图](01_garnet.md) | 从哪里查配置、路由算法和延迟统计？ |
| 02 | [MSI 如何通过 Ruby Network 发送消息](02_msi_ruby_network.md) | GetM 从哪个队列发出，谁消费它？ |
| 03 | [五个核心组件与 Packet/Flit 的完整旅程](03_garnet_components_and_flits.md) | 一条 72 B 消息怎样拆成 5 个 flit 并交付？ |
| 04 | [NI、Router、VC、Credit 与背压入门](04_garnet_flow_control_basics.md) | VC 只有 4 个槽，第 5 个 flit 何时能发？ |
| 05 | [两级交换仲裁与 Round-Robin 伪代码](05_garnet_switch_arbitration.md) | 有 credit 的 flit 为什么仍可能落选？ |
| 06 | [Garnet 核心知识点详解](06_garnet_core_concepts.md) | 怎样区分固定延迟、资源等待与竞争？ |
| 07 | [Garnet 官方章节顺序导读](07_garnet_official_order.md) | 官网各节对应本仓库的哪些实现？ |

## 后续记录方向

以下主题尚待补充，可随学习进展分别建立文档：

- 合成流量配置与运行：独立构建、流量模式和统计口径。
- 单包源码追踪：NI、Router、NetworkLink 与 CreditLink。
- 性能实验：注入率扫描、饱和、VC 与缓冲资源比较。
- 扩展机制：自定义路由、异构链路宽度和时钟域交叉。

实验过程使用[实验记录模板](../experiments/report_template.md)，保留配置、命令、原始统计与分析。
