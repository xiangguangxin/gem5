# 02 · gem5 系统架构与 Ruby 内存子系统

[Part 3 目录](README.md) · [上一章 · MSI 基础](01_msi.md) · [下一章 · SLICC](03_slicc.md)

上一章跟踪了 MSI 的权限变化。本章沿着一笔 **CPU 从 `0x1048` 读 4 B** 的请求，看看谁保存原始请求、谁追踪整行权限，以及数据返回后谁唤醒 CPU。熟悉组件后可直接看[完整时序](#read-path)或[源码速查](#source-index)。

## 1. gem5 系统架构总览

```mermaid
flowchart TB
    subgraph SYS["System · 被模拟的系统"]
        CPU["处理器核心 CPU"]
        DEV["I/O 设备与 DMA（可选）"]
        IO["I/O 互连与桥接（按需配置）"]
        subgraph H["缓存与一致性子系统 · 常见实现选择"]
            CL["Classic · Cache 与交叉开关"]
            RU["Ruby · 协议控制器与消息网络"]
        end
        MEM["内存系统 · 内存控制器与存储介质"]
        CPU <-->|取指与数据访问| H
        CPU <-->|设备寄存器访问| IO
        IO <--> DEV
        DEV <-->|可选 DMA 访存路径| H
        H <-->|内存请求与响应| MEM
    end
```

图中的双向箭头表示组件之间可以交换请求和响应，省略了中间端口和适配器。gem5 允许配置不同的系统拓扑。图中 Classic 和 Ruby 并列展示两种常见的缓存层次实现，读图时沿所选实现向下看。本章后续展开 **Ruby**。

| 组件 | 主要职责 | 与其他组件的关系 |
|---|---|---|
| [System](../../../src/sim/system.hh) | 描述被模拟系统的全局属性，包括物理地址范围、缓存行大小和内存访问模式 | 为处理器、内存及设备提供共同的系统上下文 |
| CPU | 执行指令，发出取指、读写和地址翻译相关的访存请求 | 通过端口连接缓存层次，接收数据或操作完成响应 |
| I/O 设备与 DMA | 设备提供外设功能。支持直接内存访问（DMA）的设备可以自行发起访存 | CPU 可通过设备寄存器控制设备。DMA 的连接位置和一致性要求由平台配置决定 |
| I/O 互连与桥接 | 按地址范围转发设备访问，衔接不同的端口和总线 | 连接处理器侧与设备侧。具体平台可以与内存互连共用部分通路 |
| [Classic](../../../src/mem/cache/) | 用缓存对象和互连建立缓存层次，常用一致性交叉开关传递探测请求 | 缓存处理命中、未命中、替换及一致性探测 |
| [Ruby](../../../src/mem/ruby/) | 用协议状态机描述缓存权限和数据如何在多个参与者之间转移 | 控制器通过消息网络协作，由内存侧端点连接主存 |
| [内存控制器](../../../src/mem/mem_ctrl.hh)与存储介质 | 控制器排队并调度读写，介质模型描述存储组织和访问时序 | 接收内存侧请求，返回数据或完成响应。简化模型也可以将这些职责合并 |

### Classic 和 Ruby 有什么区别？

两者都能模拟多核缓存一致性。**关键区别在于一致性规则写在哪里，以及一次权限变化在仿真中怎样展开。**

| 对比项 | Classic（常见的一致性缓存层次） | Ruby（以本章的教学 MSI 为例） |
|---|---|---|
| CPU 请求入口 | CPU 通过端口把 `Packet` 发给缓存 | `RubyPort` 接收 `Packet`，由 `Sequencer` 将请求交给缓存控制器 |
| 一致性规则 | C++ 缓存代码根据缓存块的可读、可写、脏等标志和未完成请求处理访问与探测 | SLICC 显式定义稳定态、瞬态、事件和动作，例如收到失效确认后如何改变状态 |
| 如何找到其他副本 | `CoherentXBar` 向相关端口发起探测，可用 `SnoopFilter` 缩小探测范围 | 目录记录共享者和拥有者，按协议向相应控制器发送消息 |
| 如何分析等待时间 | 关注缓存访问延迟、未命中状态寄存器（MSHR）占用、交叉开关争用和探测延迟 | 可逐条跟踪协议消息在 `MessageBuffer` 和网络中的等待，以及控制器等待数据或确认的时间 |

**同一个例子：两个核都缓存了地址 A 所在的行，核 0 现在要写 A。** 假设两份副本都只读，且没有其他并发请求。核 0 已有数据，仍需取得写权限。

- **Classic** 中，核 0 的 [Cache](../../../src/mem/cache/cache.cc) 对普通写可发出 `UpgradeReq`。[CoherentXBar](../../../src/mem/coherent_xbar.cc) 转发探测，核 1 的缓存通过 `handleSnoop` 将副本置为无效。升级完成后，核 0 获得写权限并完成写入。
- **Ruby 教学 MSI** 中，核 0 的 [缓存控制器](../../../src/learning_gem5/part3/MSI-cache.sm) 从 `S` 进入 `SM_AD`，发送 `GetM`。目录向核 1 发出 `Inv`，核 1 使副本失效并直接向核 0 回复 `InvAck`。如果目录数据先到，核 0 进入 `SM_A` 等待最后一个确认，收到后才进入 `M` 并完成写入。

**怎么选？** 如果实验主要比较缓存容量、相联度或访问延迟，通常从 Classic 入手更直接。如果要研究失效确认的到达顺序、修改协议状态转换或分析片上网络拥塞，Ruby 更适合。本章选择 Ruby，是为了跟踪上例中每条消息如何触发状态变化。目录和上述状态名属于这里选用的 MSI 协议，其他 Ruby 协议可以采用不同的组织方式。

### 配置和仿真时间由谁管理？

上图展示被模拟的硬件关系。阅读 gem5 代码还会遇到以下仿真机制，它们作用于整张图。

- **Python 配置与 SimObject** 决定创建哪些对象、各有多少个、参数如何设置以及端口怎样连接。实例化时，gem5 根据配置建立对应的 C++ 仿真对象。
- **[Port](../../../src/mem/port.hh) 与 [Packet](../../../src/mem/packet.hh)** 分别描述通信接口和经过接口的访存事务。Packet 携带命令、地址、长度及相关数据。timing 接口允许接收方暂时拒绝请求，稍后通知发送方重试。
- **时钟域与[事件队列](../../../src/sim/eventq.hh)** 决定组件何时运行。全局仿真时间以 tick 表示，各组件根据自己的时钟周期安排事件。图上的一条箭头可以跨越多个周期。

## 2. 展开 Ruby：哪些组件相互通信？

下图展示目录式 Ruby 系统的常见组织。每个框表示一类组件，可以有多个实例。实线表示请求、响应或协议消息通路，虚线表示回调或本地状态访问。外框表示 RubySystem 的管理范围。

```mermaid
flowchart TB
    CPU["CPU 侧端口"]
    DMA["DMA 设备（可选）"]
    subgraph RS["RubySystem · 全局参数与组件管理"]
        SEQ["RubyPort / RubySequencer"]
        MQ["mandatoryQueue · 本地请求队列"]
        L1["靠近 CPU 的缓存控制器（通常为 L1）"]
        LC["CacheMemory · 缓存项与数据"]
        LT["TBEs · 未完成事务"]
        DA["DMASequencer 与 DMA 控制器（可选）"]
        NET["Ruby 消息网络 · SimpleNetwork 或 Garnet"]
        L2["其他缓存层级及其控制器（L2、L3 等，可选）"]
        DIR["目录控制器"]
        DM["DirectoryMemory · 目录项"]
        MEMQ["内存侧请求与响应队列"]
        SEQ -->|RubyRequest| MQ
        MQ --> L1
        L1 -.->|完成回调| SEQ
        L1 -.-> LC
        L1 -.-> LT
        L1 <-->|MessageBuffer| NET
        DA <-->|MessageBuffer| NET
        NET <-->|MessageBuffer| L2
        NET <-->|MessageBuffer| DIR
        DIR -.-> DM
        DIR <--> MEMQ
    end
    CPU <-->|Packet| SEQ
    DMA <--> DA
    MEMQ <-->|内存端口| MEM["主存系统"]
```

### 如何读这张 Ruby 架构图？

先看 `RubySystem` 外框。框外的 CPU 和可选的 DMA 设备可以发起访存，主存系统负责处理 Ruby 提交的内存读写。框内的各个控制器独立运行协议状态机。**图中的连线表示组件之间可以怎样通信，每次访问实际经过哪些组件，由控制器根据协议和当前状态决定。**

- **从 CPU 侧看请求与响应。** CPU 通过 `RubyPort` 发送 `Packet`。`RubySequencer` 跟踪原始请求，将需要提交给本地缓存控制器的操作封装为 `RubyRequest`，放入 `mandatoryQueue`。反向的虚线表示控制器完成操作后回调 Sequencer，后者通过 RubyPort 向 CPU 返回响应。
- **从缓存控制器看本地状态。** 指向 `CacheMemory` 和 `TBEs` 的两条虚线分别表示控制器可以查询和更新缓存项、跟踪尚未完成的事务。如果本地已有所需数据和权限，控制器就可以直接回调 Sequencer，无需经过消息网络。
- **从消息网络看控制器之间的协作。** 需要其他控制器参与时，缓存控制器通过 `MessageBuffer` 收发协议消息。沿网络的各条分支，可以看到其他缓存层级、目录控制器和可选的 DMA 控制器。它们都接入同一消息网络，彼此之间的通信顺序由协议决定。
- **从目录看主存接口。** 目录控制器沿虚线访问 `DirectoryMemory`，根据目录项判断哪些缓存持有副本、谁能提供最新数据。需要访问主存时，目录控制器才通过内存侧队列和端口提交读写，并从响应队列接收结果。

### 教学版 MSI 实际连接了哪些组件？

以 [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) 配置两个 CPU 为例。每核的取指和数据请求共用一个 Sequencer 和一个 L1 控制器。两核通过 SimpleNetwork 连接同一个目录，配置中没有 L2、L3 或 DMA 控制器。图中省略系统端口代理和网络内部的交换节点。

```mermaid
flowchart TB
    C0["CPU 0"] <--> S0["Sequencer 0"]
    C1["CPU 1"] <--> S1["Sequencer 1"]
    S0 <--> A["L1 控制器 0"]
    S1 <--> B["L1 控制器 1"]
    A -.-> CA["CacheMemory 0"]
    B -.-> CB["CacheMemory 1"]
    A <--> N["SimpleNetwork · 3 个 VNet"]
    B <--> N
    N <--> D["目录控制器"]
    D -.-> DM["DirectoryMemory"]
    D <--> M["内存控制器"]
```

沿图看两条不同的返回路径。目录从内存取数时，数据从目录经网络回到请求方。若另一个 L1 持有 M，目录只需转发读请求，旧持有者就会经网络分别向请求方和目录发送数据。

### Python、SLICC 和 C++ 怎样协作？

```mermaid
flowchart LR
    subgraph Build["构建时"]
        SM["MSI 的 .sm 文件"] --> G["SLICC 编译器"]
        G --> C["生成的 C++ 控制器代码"]
    end
    subgraph Run["实例化与运行"]
        P["Python 配置"] -->|创建并连接| O["控制器实例"]
        P --> R["Sequencer、缓存与网络实例"]
        O <--> R
        E["事件队列"] -->|调度唤醒| O
    end
    C -->|编译后实例化| O
```

要改变控制器的连接方式，先看 Python 配置。要改变收到 GetS 后的动作，先看 [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm)。要追踪一次内存请求怎样转换为 Packet，再看生成的控制器所继承的 [AbstractController](../../../src/mem/ruby/slicc_interface/AbstractController.cc)。

## 3. Ruby 核心组件

### 3.1 RubySystem 与请求入口

| 组件 | 负责什么 | 需要区分的概念 |
|---|---|---|
| [RubySystem](../../../src/mem/ruby/system/RubySystem.py) | 管理 Ruby 的全局信息，包括块大小、虚拟网络数量和 Sequencer 数量 | 控制器分别执行状态转换，消息通过网络传递，无需逐条交给 RubySystem 裁决 |
| [RubyPort](../../../src/mem/ruby/system/RubyPort.cc) | 提供面向 gem5 端口的通用接口，接收 Packet、保存响应返回路径、处理重试 | 端口接受请求表示 Ruby 已接手，请求仍可能等待数据或权限 |
| [RubySequencer](04_sequencer.md) | 继承 RubyPort 的端口能力，将 CPU 请求转为 Ruby 内部请求，跟踪未完成的 Packet，并在回调时处理数据和返回响应 | 按块地址组织请求，同时保留各笔操作的字节范围和访问类型 |
| mandatoryQueue | 将 Sequencer 产生的 RubyRequest 交给本地缓存控制器 | 属于本地 MessageBuffer，消息就绪后由控制器读取，不占用控制器之间的网络 |
| DMASequencer 与 DMA 控制器 | 将设备访存接入 Ruby，并按协议参与一致性交互 | 仅在配置需要且协议支持时创建。设备端的请求粒度和缓存行为可与 CPU 不同 |

### 3.2 缓存控制器与本地状态

缓存控制器读取输入消息，结合块地址对应的状态选择动作。动作可以更新权限、读写数据、发送新消息，或者通过回调通知 Sequencer 请求已经完成。

| 结构 | 保存什么 | 为什么需要它 |
|---|---|---|
| [CacheMemory](../../../src/mem/ruby/structures/CacheMemory.hh) | 按组、路组织缓存项，维护查找和替换所需的信息 | 决定本地能否找到某行、是否有空位以及需要替换哪一行 |
| 缓存项 Entry | 协议定义的单行信息，通常包含状态和数据块 DataBlock | 同一行的数据可能已在本地，但当前权限只允许读。控制器还需查状态才能决定能否写 |
| [事务表 TBETable](../../../src/mem/ruby/structures/TBETable.hh) 与表项 TBE | 记录正在进行的协议事务，可包含瞬态、待收确认数和临时数据 | 消息分多次到达，控制器要在两次唤醒之间保留进度。哪些事务分配 TBE 由协议决定 |
| 其他缓存层级 | 可由多个控制器和存储分区组成，保存更大范围的数据或一致性信息 | 协议和配置共同决定层数、共享范围、地址映射以及各层承担的职责 |

**Sequencer 请求表和 TBE 为什么同时存在？** 前者回答“还有哪些 CPU 操作需要返回结果”，后者回答“这条缓存行的协议事务还缺什么条件”。多笔操作可以等待同一行的同一次取数，两个表的条目数因此可以不同。

### 3.3 同一行的状态存在哪里？

教学版 MSI 的 [getState() 和 setState()](../../../src/learning_gem5/part3/MSI-cache.sm#L224) 要放在一起读。查询时优先读有效 TBE，其次读有效 Entry，两者都没有则返回 I。转换结束时，`setState()` 把新状态写入所有仍有效的 Entry 和 TBE。

下表沿一条缓存行从首次读取跟到逐出。假设升级时数据先到，仍缺一条失效确认。

| 转换完成后 | Entry.CacheState | TBE.TBEState | getState() |
|---|---|---|---|
| 初始未分配 | 无 | 无 | I |
| 发出 GetS | IS_D | IS_D | IS_D |
| 读数据返回 | S | 无 | S |
| 发出 GetM | SM_AD | SM_AD | SM_AD |
| 收到数据，仍等确认 | SM_A | SM_A | SM_A |
| 收齐确认，完成写入 | M | 无 | M |
| 发出 PutM | MI_A | 无 | MI_A |
| 收到 PutAck | 无 | 无 | I |

`SM_A` 时，两处状态相同，剩余确认数只保存在 TBE 中。`MI_A` 时，控制器依靠保留的 Entry 等待 PutAck。可见 Entry 也能记录瞬态，是否分配 TBE 要看具体转换。

### 3.4 目录和主存的分工

| 组件 | 核心问题 | 主要职责 |
|---|---|---|
| [目录控制器](07_directory_controller.md) | 谁能提供最新数据？授予权限前还要通知谁？ | 根据目录状态选择数据来源，协调转发、失效、写回和权限变更 |
| [DirectoryMemory](../../../src/mem/ruby/structures/DirectoryMemory.hh) | 某个块地址对应哪些一致性记录？ | 保存协议定义的目录项，常见字段包括状态、共享者集合和独占持有者 |
| 内存侧队列与端口 | 怎样把协议动作交给主存系统？ | 请求队列暂存读写操作，内存端口连接外部内存系统，响应队列把返回结果交给协议控制器 |
| 主存系统 | 何时能完成实际的内存访问？ | 根据内存模型处理排队、读写与时序，向请求端返回结果 |

在写回式缓存中，最新数据可能只存在于某个缓存内，主存副本仍是旧值。因此目录控制器需要先判断数据来源。内存控制器负责调度已经交给主存的读写，两者的职责在这里分开。

### 3.5 消息队列与互连网络

```mermaid
flowchart LR
    S["发送控制器"] --> O["输出 MessageBuffer"]
    O --> N["网络 · 路由与传输"]
    N --> I["输入 MessageBuffer"]
    I --> R["接收控制器"]
```

- **[MessageBuffer](05_message_buffer.md)** 保存等待处理的消息，记录最早就绪时间，并安排消费者唤醒。消息已经在队列里、已经就绪、已经被控制器处理，是三个不同的时间点。
- **虚拟网络（VNet）** 对不同用途的消息进行逻辑分组。协议可以将请求、转发、响应分开，使解除等待所需的响应有独立的接收通道。分组数量和用途由协议定义。
- **拓扑与路由** 分别决定哪些节点之间有链路、消息经哪些链路到达目的地。控制器依据协议指定目的地，网络负责传送。
- **[SimpleNetwork](../../../src/mem/ruby/network/simple/) 与 [Garnet](../part5/README.md)** 提供不同粒度的传输模型。前者通过交换节点、链路和缓冲区模拟消息传输，后者进一步模拟 flit、虚拟通道、交换仲裁和 credit 流控。

队列也用于本地通信和内存侧通信。判断一条消息是否经过网络，要看队列两端接到了哪里。

## 4. 一笔访问会用到哪些消息？

| 类型 | 使用位置 | 在教学版 MSI 中的例子 |
|---|---|---|
| [Request](../../../src/mem/request.hh) | gem5 访存请求的属性 | 地址、长度和访问标志 |
| Packet | CPU 与 Ruby 之间、目录与主存之间 | 关联 Request，携带 ReadReq、ReadResp 等命令和数据 |
| RubyRequest | Sequencer 到本地控制器 | LD、ST、IFETCH |
| [RequestMsg](../../../src/learning_gem5/part3/MSI-msg.sm) | 控制器间的请求与转发 | GetS、GetM、Inv、PutM、PutAck |
| ResponseMsg | 控制器间的数据与失效确认 | Data、InvAck |
| MemoryMsg | 目录与内存端口之间的本地队列 | MEMORY_READ、MEMORY_WB |
| Event | 控制器根据输入在本地触发 | Load、DataOwner、MemAck |

同一条 `Data` 消息到达 L1 后，可能触发不同事件。来自另一个 L1 的数据触发 `DataOwner`，来自目录的数据还要结合待收确认数判断。具体规则见[上一章的消息与事件映射](01_msi.md#lookup)。

### CPU 侧如何确定访问范围？

[MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm) 将 `mandatoryQueue` 声明为 `MessageBuffer *`。队列内部成员见[源码速查](#source-index)。这里需要区分队列和队列中的 [RubyRequest](../../../src/mem/ruby/slicc_interface/RubyRequest.hh)。

- `m_PhysicalAddress` 和 `m_Size` 表示本次操作访问哪些字节，`m_LineAddress` 表示控制器应查找哪条缓存行。例如，块大小为 64 B 时，从 `0x1048` 读 4 B，对应的行地址是 `0x1040`。
- `m_Type` 表示交给协议的请求类型，`m_pkt` 指向原始 Packet。
- Sequencer 根据控制器的 `mandatoryQueueLatency()` 设置入队延迟。MSI 的输入端口 `mandatory_in` 用 `isReady(clockEdge())` 检查就绪情况，再通过 `peek` 查看队首消息。具体状态转换中的 `popMandatoryQueue` 才会移除消息。

### 教学版 MSI 如何分配 VNet？

对照 [L1 队列声明](../../../src/learning_gem5/part3/MSI-cache.sm#L58)、[目录队列声明](../../../src/learning_gem5/part3/MSI-dir.sm#L63)和 [Python 连线](../../../configs/learning_gem5/part3/msi_caches.py#L158)，可以从发送队列追到接收队列。

| VNet | 发送队列 | 接收队列 | 消息 |
|---|---|---|---|
| 0 请求 | L1 的 requestToDir | 目录的 requestFromCache | GetS、GetM、PutS、PutM |
| 1 转发 | 目录的 forwardToCache | L1 的 forwardFromDir | 转发的 GetS、GetM、Inv、PutAck |
| 2 响应 | 目录的 responseToCache | L1 的 responseFromDirOrSibling | Data |
| 2 响应 | L1 的 responseToDirOrSibling | 另一 L1 的 responseFromDirOrSibling | Data、InvAck |
| 2 响应 | L1 的 responseToDirOrSibling | 目录的 responseFromCache | Data |

注意 `PutAck` 和 `InvAck` 的路径不同。前者由目录通过转发网络发给逐出方，后者由失效方通过响应网络直接发给写请求者。`mandatoryQueue`、`requestToMemory` 和 `responseFromMemory` 都是本地队列，不占用 VNet。

### 目录怎样把 MemoryMsg 交给主存？

1. [目录控制器](../../../src/learning_gem5/part3/MSI-dir.sm#L215) 把 MemoryMsg 放入 `requestToMemory`。
2. [serviceMemoryQueue()](../../../src/mem/ruby/slicc_interface/AbstractController.cc#L265) 读取消息，创建新的 Request 和 Packet，通过内存端口发送。普通 timing 请求若被拒绝，消息保留在队首，等待重试。
3. [recvTimingResp()](../../../src/mem/ruby/slicc_interface/AbstractController.cc#L377) 将返回的 Packet 转成 MemoryMsg，放入 `responseFromMemory`。目录的 `memQueue_in` 根据消息类型触发 `MemData` 或 `MemAck`。

CPU 只读 4 B 时，Sequencer 仍保存这笔 4 B 请求的原始 Packet。目录为一次整行读创建另一份 Packet，两端可以有不同的地址和长度。

<a id="read-path"></a>

## 5. 一次访存请求的完整生命周期

### L1 读未命中，目录从内存取数

假设缓存行大小为 64 B，CPU 从 `0x1048` 读 4 B。L1 和目录对 `0x1040` 这一行均处于 I，缓存有空路，TBE 也有空位。图中将目录的内存队列和端口合并为一个参与者。

```mermaid
sequenceDiagram
    participant C as CPU
    participant Q as RubyPort / Sequencer
    participant L as L1 控制器
    participant D as 目录
    participant P as 内存侧队列与端口
    participant M as 主存
    C->>Q: ReadReq · 0x1048，4 B
    Q->>L: mandatoryQueue 中的 RubyRequest · LD
    Note over L: Load 触发 I → IS_D，分配 Entry 和 TBE
    L->>D: VNet 0 · GetS，0x1040
    Note over L: 请求已出队，CPU 仍在等待
    D->>P: MEMORY_READ，目录进入 S_m
    P->>M: ReadReq · 0x1040，64 B
    M-->>P: ReadResp · 整行数据
    P-->>D: MemoryMsg 触发 MemData
    D-->>L: VNet 2 · Data，Acks = 0
    Note over L: DataDirNoAcks 触发 IS_D → S
    L-->>Q: readCallback · 整行数据
    Q-->>C: ReadResp · 偏移 8 起的 4 B
```

### 本地请求出队后，谁还记得它？

1. RubyPort 将返回端口压入 Packet 的状态栈。Sequencer 把请求登记到 `m_RequestTable[0x1040]`，再把 RubyRequest 放入 mandatoryQueue。
2. 控制器执行 `transition(I, Load, IS_D)`，依次预留缓存项、分配 TBE、发送 `GetS`、移除 mandatoryQueue 队首。此时 **本地请求已经出队，CPU 仍在等待**。Sequencer 保留原始 Packet，TBE 记录该行正在等数据。
3. 目录控制器通过 DirectoryMemory 找到该行的目录项，根据状态决定由谁提供数据。控制器间的请求和响应通过网络两端的 MessageBuffer 传递。
4. 本例中，目录的 Data 触发 `DataDirNoAcks` 后，缓存控制器从 `IS_D` 转到 `S`。它将整行数据写入缓存、释放 TBE，并通过 `externalLoadHit` 回调 Sequencer。Sequencer 根据原始 Packet 取出偏移 8 开始的 4 个字节，RubyPort 沿保存的端口返回响应。

### 换一个初始状态，哪些步骤会改变？

| 场景 | 消息路径 | CPU 操作何时可以完成 |
|---|---|---|
| 本地 S 或 M，CPU 读 | L1 直接回调 Sequencer，无需网络和目录 | 本地读命中后 |
| 本地 I，另一 L1 持有 M，CPU 读 | 目录转发 GetS，旧 Owner 向读者和目录各发一份 Data | 读者收到旧 Owner 数据即可，目录另等写回确认 |
| 本地 S，另一 L1 也持有 S，CPU 写 | 目录收到 GetM 后向内存取数，同时向另一 L1 发 Inv | 写请求者收到目录数据并收齐 InvAck 后，两者顺序不限 |

## 6. 消息到达后，谁让控制器继续运行？

以 GetS 返回的数据到达 L1 的输入队列为例。网络负责把消息送到队列，控制器在被唤醒后检查是否能处理它。

```mermaid
flowchart TD
    A["MessageBuffer.enqueue"] --> B["按就绪时间安排消费者唤醒"]
    B --> C["事件队列调度 Controller.wakeup"]
    C --> D["检查 in_port"]
    D --> E{"isReady 成立？"}
    E -->|否| F["检查其他输入端口"]
    E -->|是| G["peek 查看消息，trigger 触发事件"]
    G --> H{"当前状态和资源允许处理？"}
    H -->|否| I["按协议等待或重试"]
    H -->|是| J["执行动作，按转换规则出队并更新状态"]
    J -->|若发出新消息| A
```

[MessageBuffer 入队逻辑](../../../src/mem/ruby/network/MessageBuffer.cc#L300) 根据消息就绪时间安排消费者唤醒。教学版 [L1 输入端口](../../../src/learning_gem5/part3/MSI-cache.sm#L302) 依次检查响应、转发和本地请求。一次唤醒能处理的转换数量还受控制器每周期转换上限约束。

例如，L1 处于 SM_AD 时收到 FwdGetM，消息即使已就绪也要等待。响应端口仍可处理让本次升级完成的数据和确认。等 L1 进入 M，才能处理转发并交出最新数据。这里的 `stall` 保留队首消息，和把消息移入按地址管理的等待表是两种操作。仿真时间如何推进可参阅 [EventQueue 笔记](../part6/event-queue.zh.md)。

<a id="source-index"></a>

## 7. 源码阅读与成员变量速查

| 想弄清的问题 | 优先查看 |
|---|---|
| 系统创建了哪些组件，各有几个，端口接到哪里？ | Python 层次配置与运行目录的 `config.ini`，重点看对象路径、端口对端和时钟域 |
| CPU 请求如何进入 Ruby，又怎样返回？ | [RubyPort.cc](../../../src/mem/ruby/system/RubyPort.cc) 和 [Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc) |
| 哪个控制器可以授予权限、发送消息或结束事务？ | [教学版 MSI](../../../src/learning_gem5/part3/) 与[其他协议](../../../src/mem/ruby/protocol/)中的状态、输入端口、转换和动作 |
| 数据、权限和未完成进度分别放在哪里？ | 协议定义的 Entry、TBE 与 [Ruby 存储结构](../../../src/mem/ruby/structures/) |
| 消息为什么还没有被接收端处理？ | [MessageBuffer.cc](../../../src/mem/ruby/network/MessageBuffer.cc)、[网络实现](../../../src/mem/ruby/network/)和接收控制器的输入端口 |

### RubyPort 如何记住响应要发回哪里？

在 [RubyPort.hh](../../../src/mem/ruby/system/RubyPort.hh) 和 [RubyPort.cc](../../../src/mem/ruby/system/RubyPort.cc) 中，沿普通 CPU 时序请求的路径看，端口需要分别记住请求的来源、去向和重试对象。

| 成员 | 作用 |
|---|---|
| `response_ports`、`SenderState::port` | 前者是一组面向请求方的响应端口。`recvTimingReq()` 把接收端口保存在 Packet 的发送者状态栈上，完成时弹出该状态，找到原来的端口。 |
| `m_controller`、`m_mandatory_q_ptr` | 分别指向本地控制器和它的请求队列。`RubyPort::init()` 通过 `m_controller->getMandatoryQueue()` 取得队列指针。 |
| `retryList` | 保存等待重试通知的端口。请求被拒绝时，原请求方保留 Packet，收到通知后再尝试发送。 |
| `m_ruby_system`、`m_version` | 分别指向所属 RubySystem、标识该实例的编号。 |

### RubySequencer 如何跟踪同一行上的多笔访问？

[Sequencer.py](../../../src/mem/ruby/system/Sequencer.py) 中的 `RubySequencer` 对应 C++ 的 [Sequencer](../../../src/mem/ruby/system/Sequencer.hh)。[makeRequest()](../../../src/mem/ruby/system/Sequencer.cc) 对 Packet 分类并登记请求，需要交给控制器时再由 `issueRequest()` 构造 RubyRequest。

| 成员 | 作用 |
|---|---|
| `m_RequestTable` | 键是缓存行地址，值是 `SequencerRequest` 列表。同一行的多笔访问保留各自的记录，回调时根据操作类型决定哪些可以一起完成、哪些需要再次发出。 |
| `SequencerRequest::pkt`、`issue_time` | 保存原始 Packet 指针和登记请求时的周期。Packet 保留具体字节地址和长度，时间戳用于计算延迟和检查超时。 |
| `m_type`、`m_second_type` | 前者记录 Sequencer 处理该操作时使用的类型，后者用于向协议发出请求。两者可以不同。 |
| `m_outstanding_count`、`m_max_outstanding_requests` | 记录未完成请求数及其上限。同一行可以挂多笔请求，所以请求数可能大于表中不同地址的数量。 |
| `deadlockCheckEvent`、`m_deadlock_threshold` | 定期检查未完成请求的等待时间，帮助定位长期没有进展的访问。 |

### CacheMemory 如何定位一条缓存行？

[CacheMemory.cc](../../../src/mem/ruby/structures/CacheMemory.cc) 将查找分成两步。先用地址算出组号，再在该组中确定路号。

| 成员 | 作用 |
|---|---|
| `m_cache_size`、`m_block_size`、`m_cache_assoc` | 分别是容量、块大小和相联度。组数 `m_cache_num_sets` 等于容量除以块大小和相联度的乘积。 |
| `m_start_index_bit`、`m_cache_num_set_bits` | 指定从地址的哪一位开始取组索引，以及取多少位。 |
| `m_tag_index`、`m_cache` | 前者将行地址映射到路号，后者按 `[组号][路号]` 保存 `AbstractCacheEntry*`。找到表项后还要检查访问权限。 |
| `m_replacementPolicy_ptr`、`replacement_data` | 前者指向替换策略，后者按组、路保存策略所需的元数据，供选择牺牲行时使用。 |
| `tagArray`、`dataArray` | 可模拟标签和数据阵列的 Bank 冲突，取决于 `resourceStalls` 及协议是否调用 [资源检查和记录接口](../../../src/mem/ruby/structures/CacheMemory.cc#L644)。教学版 MSI 未调用这两个接口。缓存行的实际数据字段由协议定义。 |

### Entry 和 TBE 如何共同描述一条缓存行？

[AbstractCacheEntry.hh](../../../src/mem/ruby/slicc_interface/AbstractCacheEntry.hh) 提供通用成员，包括行地址 `m_Address`、访问权限 `m_Permission` 和最近访问时刻 `m_last_touch_tick`。具体的 Entry 和 TBE 字段随协议和控制器而变。下表采用教学版 [MSI 缓存控制器](../../../src/learning_gem5/part3/MSI-cache.sm) 的定义。

| 结构 | 成员 | 作用 |
|---|---|---|
| Entry | `CacheState`、`DataBlk` | 记录本地协议状态和整行数据。协议通过状态到权限的映射，决定当前允许哪些访问。 |
| TBE | `TBEState` | 保存事务当前的协议状态。例如 `IS_D` 表示已发起共享读，正在等待数据。 |
| TBE | `DataBlk` | 为事务预留的数据块，功能访问可通过 `testAndRead`、`testAndWrite` 访问它。虽然字段注释提到 `MI_A`，但本版的 `M → MI_A` 只发送 `PutM`，没有分配 TBE，缓存项保留到收到 `PutAck`。 |
| TBE | `AcksOutstanding` | 跟踪失效确认。确认可能先于目录数据到达，因此计数可以暂时为负，收到目录消息后再加上其中的 `Acks`。 |
| TBETable | `m_map`、`m_number_of_TBEs` | 哈希表按行地址保存 TBE，后者限定表容量。`allocate()` 创建一条记录，`deallocate()` 在事务结束时移除它。 |

### MessageBuffer 如何决定何时可以取消息？

[MessageBuffer.hh](../../../src/mem/ruby/network/MessageBuffer.hh) 定义队列成员，[MessageBuffer.cc](../../../src/mem/ruby/network/MessageBuffer.cc) 实现入队、就绪检查和出队。

| 成员 | 作用 |
|---|---|
| `m_prio_heap`、`m_consumer` | 堆保存消息指针，最早可用的消息排在堆顶。入队时按消息的可用时刻安排消费者唤醒。 |
| `m_strict_fifo`、`m_last_arrival_time` | 普通非随机路径启用严格 FIFO 且未绕过检查时，若后入队消息预计更早到达，会触发 [panic](../../../src/mem/ruby/network/MessageBuffer.cc#L258)。随机延迟路径则会参考上一条消息的到达时间生成延迟。 |
| `m_max_size`、`m_max_dequeue_rate`、`m_dequeues_this_cy` | 分别约束容量、每周期出队上限并记录本周期已出队数。即使队首消息已到达，用完本周期额度后也要继续等待。 |
| `m_stall_msg_map`、`m_deferred_msg_map` | 前者按地址保存从队首移出、等待重新处理的消息，后者按地址暂存推迟入队的消息。 |

例如，控制器在第 10 周期入队，设定延迟为 2 个周期。假设时钟相同且没有额外延迟，第 12 周期才能看到就绪消息。此时 `peek()` 只读取队首，`dequeue()` 才将它移走。

### DirectoryMemory 如何根据地址找到目录项？

[DirectoryMemory.cc](../../../src/mem/ruby/structures/DirectoryMemory.cc) 先判断地址归属，再定位本地槽位。这里有两个容易混淆的判断。

- `isPresent(addr)` 检查地址是否落在本实例管理的 `addrRanges` 中。即使返回真，该块也可能还没有分配目录项。
- `mapAddressToLocalIdx()` 根据地址范围内的偏移和 `m_block_size` 计算本地下标。`m_num_entries` 等于所管理的字节数 `m_size_bytes` 除以块大小。`m_entries` 是目录项指针数组，初始槽位为空，`lookup()` 返回对应槽位的指针。

教学版 [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm) 的 `getDirectoryEntry()` 按需分配目录项。这里的 Entry 用 `DirState` 记录目录状态，用两个 `NetDest` 集合 `Sharers` 和 `Owner` 分别记录共享者和独占持有者。与缓存侧 Entry 相比，这个定义没有 `DataBlk` 字段。

下一章进入 [SLICC](03_slicc.md)，把图中的控制器拆成输入端口、事件、状态转换和动作。
