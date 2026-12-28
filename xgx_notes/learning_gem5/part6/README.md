# Part 6 · 事件驱动仿真与 SystemC 联合建模

假设用 gem5 模拟 CPU 和内存，用 SystemC 描述一个 NPU。CPU 写寄存器启动 NPU，NPU 从主存读取数据，计算 10 ns 后更新完成标志。要解释这段行为，需要分清两件事：**谁推进仿真时间，谁传递访存事务。**

```mermaid
flowchart TB
    EQ["gem5 EventQueue"] -.->|事件回调| G["gem5 CPU、互连与内存"]
    EQ -.->|TimeSlot 和 readyEvent| S["SystemC Scheduler"]
    S -.->|运行就绪进程| N["SystemC NPU"]
    G <-->|Packet| B["TLM Bridge"]
    B <-->|generic payload| N
```

虚线表示调度关系，实线表示事务通路。图中的桥概括两种方向，具体使用哪一种取决于谁发起访问。本部分以 **gem5 内置的 SystemC 内核** 为准。

| 阅读顺序 | 读完后可以解释 |
|---|---|
| [01 · gem5 事件队列与离散事件仿真](01_event_queue.md) | 为什么两个回调能在同一个 tick 运行，下一次回调又可以直接跳到未来？ |
| [02 · SystemC 进程调度与仿真时间](02_systemc_scheduler.md) | NPU 等待 10 ns 时，CPU 为什么还能继续运行？ |
| [03 · gem5 与 SystemC 的 TLM 桥接](03_tlm_bridge.md) | CPU 访问设备和设备读取主存分别经过哪座桥？请求受阻时谁负责重试？ |

三章依次讲架构、运行机制和例子。文中的时间线是按给定条件推演的示例。要对照实际日志，可以继续阅读[双桥实验指南](../../tlm_bridge_learning_path.md)和[配套脚本](../experiments/tlm_bridge_loopback.py)。该脚本用流量发生器和简单内存验证双桥通路，不含 NPU 模型。

[返回学习导航](../README.md) · [Part 4 设备接入练习](../part4/systemc_integration.md)
