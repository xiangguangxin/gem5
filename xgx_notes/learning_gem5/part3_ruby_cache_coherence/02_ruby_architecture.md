# 02 · gem5 系统架构与 Ruby 内存子系统

[Part 3 目录](README.md) · [上一章 · MSI 基础](01_msi.md) · [下一章 · SLICC](03_slicc.md)

## 1. Ruby 用来做什么？

**Ruby 是 gem5 中用于模拟缓存层次、缓存一致性协议和片上互连的内存系统模型。** 它可以模拟多个核心读写同一条缓存行时，数据和访问权限如何在缓存之间转移，以及这些操作需要多长时间。

上一章里，A 和 B 都持有 X 的共享副本。A 想写 X，必须等到目录返回数据，并收到 B 的失效确认。如果 B 很快就回复了确认，A 的写入还要等多久？

用 Ruby 模拟这个过程，就能分别追踪目录取数和 B 回复确认这两条路径。通过对照消息的收发时刻和控制器的状态变化，可以判断哪条路径决定了这次写入的完成时间。还可以改变网络延迟，观察两条路径的先后顺序和写入耗时怎样变化。

本章使用的**教学版 MSI** 规定了控制器何时可以授予读写权限、需要发送哪些消息。**Ruby** 负责模拟控制器执行这些规则、网络传递消息的过程。换用其他一致性协议，控制器的状态和消息也会随之改变。

### Ruby 在 gem5 系统中的位置

![Ruby 在 gem5 系统中的位置](images/ruby/system.svg)

从 CPU 沿着“取指与数据访问”向下看，首先遇到缓存与一致性子系统。缓存可以在本地满足一部分访问，也可以向其他缓存或主存请求数据。图中的 Classic 和 Ruby 是这一层的两种常见实现。选择 Ruby 时，CPU 仍通过 gem5 的端口提交请求，主存仍负责处理内存读写，二者之间的缓存和一致性工作由 Ruby 承担。

图的另一条分支连接 I/O 设备。CPU 可以通过设备寄存器控制外设，支持直接内存访问（DMA）的设备也可以自行发起访存。DMA 是否经过 Ruby 取决于平台配置。图中双向箭头概括请求与响应，省略了中间端口和适配器。

接下来展开图中的 Ruby，看看上一章的 L1 和目录各自保存了哪些信息，以及它们通过什么通路交换消息。

<a id="ruby-map"></a>

## 2. Ruby 整体架构

下图展示目录式 Ruby 系统。外框表示 `RubySystem` 的管理范围，框外是发起访存的 CPU、可选的 DMA 设备和提供存储的主存系统。实线表示请求、响应或协议消息的通路，虚线表示完成回调或对本地数据结构的访问。

![Ruby 整体架构](images/ruby/architecture.svg)

**交互式架构分析（Archify 数据模型）**：

- [Ruby 整体架构 HTML 预览](diagrams/archify/ruby-architecture-preview.html)：下载后用本地浏览器打开，点击组件查看职责、连接及源码引用，支持本地读命中、主存取数和远端缓存取数三种视角。
- [Archify 原生 JSON](diagrams/archify/ruby-architecture.json)：包含 14 个组件、20 条有向关系及源码引用，可作为 Archify 的候选架构图输入。

分析基于源码提交 [`b10cf95`](https://github.com/xiangguangxin/gem5/commit/b10cf954569f6414f303da3e8e25e450941788bd)。JSON 已通过 Archify 官方 Schema 校验；HTML 为基于原 SVG 和候选 JSON 的独立交互预览，尚未经过 Archify 官方运行时渲染或浏览器验收。原 SVG 保留不变。

### 从图上分清三类连接

先看 CPU 到 L1 的一段。CPU 通过端口提交 `Packet`，Sequencer 把需要交给控制器的请求放入本地队列 `mandatoryQueue`。返回方向的虚线绕过了这条队列，因为 L1 完成操作时会直接调用 Sequencer 的回调函数，由它向 CPU 返回结果。

再看从 L1 指向本地存储的两条虚线。假设 CPU 要读缓存行 X，L1 控制器先查 `CacheMemory`：这里保存缓存行的数据和当前权限。若 X 已在本地且可读，控制器直接返回数据。若 X 不在本地，控制器发出 `GetS`，并用事务缓冲表项（TBE）记住“X 正在等待数据”，以便数据返回时接着处理。

目录侧也有这种“查询记录，再执行协议动作”的关系，但记录的内容不同。目录控制器查询 `DirectoryMemory` 中 X 的目录项，得知共享者或独占持有者，再决定从主存取数还是向持有者转发请求。`DirectoryMemory` 保存目录记录，`CacheMemory` 保存 L1 的缓存项，TBE 保存尚未完成的事务进度；发送消息和改变状态的动作由相应控制器执行。

最后看图中央的消息网络。L1、其他缓存层级、目录和可选的 DMA 控制器都可以通过网络交换消息。L1 读命中时不需要进入网络，远端 L1 提供数据时也可以直接发给请求方。只有需要访问主存时，目录才会使用图下方的内存侧队列和端口。

[RubySystem](../../../src/mem/ruby/system/RubySystem.py) 管理块大小、虚拟网络数量和 Sequencer 数量等全局配置。每个控制器独立执行自己的协议状态机，无需把每条消息交给 `RubySystem` 处理。

<a id="msi-l1"></a>

### 教学版 MSI 保留了图中的哪些组件？

以 [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) 配置两个 CPU 为例。与 [Part 1 中分开的 L1I 和 L1D](../part1/cache.md#split-l1) 不同，这里**每个核心各有一个统一 L1**。同一核心的取指和数据请求通过[同一个 Sequencer](../../../configs/learning_gem5/part3/msi_caches.py#L111) 进入 L1 控制器，其中取指 `IFETCH` 和普通读 `LD` 都会触发 [Load 事件](../../../src/learning_gem5/part3/MSI-cache.sm#L432)。

两核通过 SimpleNetwork 连接同一个目录，配置中没有 L2、L3 或 DMA 控制器。图中省略系统端口代理和网络内部的交换节点。

![教学版 MSI · 双核拓扑](images/ruby/dual_core.svg)

把两张图对照起来看，通用图中的一个 L1 控制器框在这里展开成了 A、B 两个实例，分别对应核 0 和核 1。它们运行相同的协议，各自维护缓存数据和状态，共用一个网络和一个目录。Sequencer 与 L1 之间的双向箭头合并了本地请求队列和完成回调两条路径。

### 图中的控制器对应哪些类？

[双核配置](../../../configs/learning_gem5/part3/msi_caches.py#L74) 创建两个 `L1Cache` 实例和一个 `DirController` 实例。下表中的 Python 父类和 C++ 类都由 SLICC 根据协议文件生成。

| 图中组件 | Python 配置类 | Python 父类 | C++ 类 | 协议定义 |
|---|---|---|---|---|
| L1 A、L1 B | [L1Cache](../../../configs/learning_gem5/part3/msi_caches.py#L114) | `MSI_L1Cache_Controller` | `L1Cache_Controller` | [MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm#L44) |
| 目录控制器 | [DirController](../../../configs/learning_gem5/part3/msi_caches.py#L180) | `MSI_Directory_Controller` | `Directory_Controller` | [MSI-dir.sm](../../../src/learning_gem5/part3/MSI-dir.sm#L47) |

两个 C++ 类都位于 `gem5::ruby::MSI` 命名空间，继承自 [AbstractController](../../../src/mem/ruby/slicc_interface/AbstractController.hh#L85)。L1 控制器查询 `CacheMemory` 中的缓存项来判断能否本地命中，目录控制器查询 `DirectoryMemory` 中的目录项来决定向谁取数。

## 3. 控制器如何分工，状态存在哪里？

### 3.1 CPU 接口与本地请求队列

架构图把 `RubyPort` 和 `RubySequencer` 画在同一个框里，因为 Python 中的 `RubySequencer` 对应 C++ 的 `Sequencer`，它继承了 `RubyPort` 的端口接口。两者各自解决一个问题。

- [RubyPort](../../../src/mem/ruby/system/RubyPort.cc) 负责与 CPU 通信。它接收 Packet，记住响应应当返回哪个端口，并在请求暂时无法接收时处理重试。
- [Sequencer](04_sequencer.md) 负责跟踪尚未完成的 CPU 操作。它按缓存行地址登记请求，同时保留每笔操作的原始 Packet，以便完成时找到具体的字节范围和访问类型。

从数据结构看，C++ 的 [Sequencer 类](../../../src/mem/ruby/system/Sequencer.hh#L85) 继承 `RubyPort`，内部用 `std::unordered_map<Addr, std::list<SequencerRequest>> m_RequestTable` 跟踪普通访存请求。键是缓存行地址，值是等待该行的一组请求。每个 [SequencerRequest](../../../src/mem/ruby/system/Sequencer.hh#L63) 保存原始 `Packet`、请求类型和发起周期；`m_outstanding_count` 记录尚未完成的请求总数。

以双核教学版 MSI 为例，每个 CPU 对应一个 Sequencer 和一个 L1 控制器。下面只展开其中一组。`mandatoryQueue` 是[配置中创建](../../../configs/learning_gem5/part3/msi_caches.py#L163)的 `MessageBuffer`，Sequencer 持有指向它的指针，L1 控制器从中取消息。

```text
RubySystem
└── CPU 0 对应的对象
    ├── Sequencer 0
    │   └── m_RequestTable[0x1040]
    │       └── SequencerRequest：保留原始 CPU Packet
    └── L1 控制器 A
        └── mandatoryQueue（MessageBuffer）
            └── m_prio_heap：保存待处理的 RubyRequest
```

这棵树按一个 CPU 的相关对象分组，队列同时由 Sequencer 引用。`m_RequestTable` 是 [Sequencer 的成员](../../../src/mem/ruby/system/Sequencer.hh#L244)，`m_prio_heap` 是 [MessageBuffer 的成员](../../../src/mem/ruby/network/MessageBuffer.hh#L208)。一笔 CPU 请求会在前者留下待完成的记录，Sequencer 另构造 `RubyRequest` 放入后者；两个位置保存的对象类型和移除时机不同。

沿一次读请求看，Sequencer 接收 CPU 的 Packet，记下原始地址和长度，再构造 `RubyRequest` 放入 `mandatoryQueue`。这个队列是连接 Sequencer 和本地 L1 控制器的 `MessageBuffer`。L1 控制器判断缓存行是否已有数据和读权限，必要时向目录发消息。它取走队首请求后，Sequencer 仍保留原始 Packet，等待控制器完成访问并回调。

例如 CPU 读取 `0x1048` 开始的 4 B，L1 未命中时会取回 `0x1040` 开始的 64 B 缓存行。控制器取得整行并回调后，Sequencer 根据原始 Packet 选出行内偏移 8～11 的 4 B，通过 RubyPort 返回 CPU。**Sequencer 跟踪 CPU 请求并交付结果，L1 控制器处理缓存行的数据和权限。**

### 3.2 缓存控制器与本地状态

缓存控制器读取输入消息，结合块地址对应的状态选择动作。动作可以更新权限、读写数据、发送新消息，或者通过回调通知 Sequencer 请求已经完成。

下表针对教学版 MSI。控制器行列出协议定义中的关键操作；存储结构行列出实际字段和查询、分配接口。SLICC 的 `action(...)` 是协议动作，由生成的控制器在状态转换中执行。

| 组件或结构 | 核心数据 | 核心方法或协议动作 | 在本例中的作用 |
|---|---|---|---|
| [L1 缓存控制器](../../../src/learning_gem5/part3/MSI-cache.sm) | `cacheMemory`、`TBEs`，以及连接 Sequencer 和网络的队列 | `getState()`、`setState()`；`sendGetS`、`sendGetM`、`popMandatoryQueue` | 根据本地状态处理 Load、Store 和收到的协议消息 |
| [CacheMemory](../../../src/mem/ruby/structures/CacheMemory.hh) | 按组、路保存的缓存项及替换信息 | `lookup()`、`cacheAvail()`、`cacheProbe()`、`allocate()` | 查找缓存行，判断能否分配新行或需要替换哪一行 |
| [L1 缓存项 Entry](../../../src/learning_gem5/part3/MSI-cache.sm#L155) | `CacheState`、`DataBlk` | 由控制器通过 `getState()`、`setState()` 读取或更新状态 | 保存一条缓存行的数据及其 MSI 状态 |
| [事务表 TBETable 与 TBE](../../../src/mem/ruby/structures/TBETable.hh) | 按行地址索引的 TBE；每项有 `TBEState`、`DataBlk`、`AcksOutstanding` | `lookup()`、`areNSlotsAvailable()`、`allocate()`、`deallocate()` | 在数据或失效确认尚未到齐时保存事务进度 |
| [目录控制器](../../../src/learning_gem5/part3/MSI-dir.sm) | `directory` 及网络、内存侧队列 | `getDirectoryEntry()`、`setState()`；`sendMemRead`、`sendFwdGetS`、`sendInvToSharers` | 根据目录项选择数据来源并协调权限转移 |
| [目录项 Entry](../../../src/learning_gem5/part3/MSI-dir.sm#L129) | `DirState`、`Sharers`、`Owner` | 由 `getDirectoryEntry()` 查找或按需分配，控制器动作更新共享者和持有者 | 记录一条缓存行由谁共享、由谁独占持有 |

### CacheMemory 的主要成员和方法

[`CacheMemory`](../../../src/mem/ruby/structures/CacheMemory.hh) 是 Ruby cache 的 C++ 存储结构。它保存某个 cache controller 本地的缓存项，而不是负责决定 MSI/MESI 状态转换的协议状态机。

主要成员包括：

```cpp
std::unordered_map<Addr, int> m_tag_index;
std::vector<std::vector<AbstractCacheEntry*> > m_cache;
replacement_policy::Base *m_replacementPolicy_ptr;
BankedArray dataArray;
BankedArray tagArray;
int m_cache_size;
int m_cache_num_sets;
int m_cache_assoc;
int m_block_size;
std::vector<std::vector<ReplData> > replacement_data;
```

- `m_tag_index`：把 cache line 地址映射到 cache 中的位置；
- `m_cache`：按 set 和 way 保存 `AbstractCacheEntry`；
- `m_replacementPolicy_ptr`：替换策略，例如 LRU 或 TreePLRU；
- `dataArray` / `tagArray`：模拟数据阵列和标签阵列访问；
- `m_cache_size`、`m_cache_num_sets`、`m_cache_assoc`、`m_block_size`：描述 cache 容量、组数、相联度和块大小；
- `replacement_data`：保存每个 cache entry 的替换策略元数据。

主要方法包括：

```cpp
tryCacheAccess(address, type, data_ptr)
testCacheAccess(address, type, data_ptr)
isTagPresent(address)
cacheAvail(address)
lookup(address)
allocate(address, new_entry)
deallocate(address)
cacheProbe(address)
setMRU(address)
setLocked(address, context)
clearLocked(address)
isLocked(address, context)
```

- `tryCacheAccess()`：执行完整 cache access，判断命中并返回数据块；
- `testCacheAccess()`：进行较轻量的访问检查；
- `isTagPresent()`：检查 cache line 是否存在；
- `cacheAvail()`：检查是否有可用 entry；
- `lookup()`：查找地址对应的 `AbstractCacheEntry`；
- `allocate()` / `deallocate()`：分配或释放 cache entry；
- `cacheProbe()`：找出发生冲突时可能被替换的 cache line；
- `setMRU()`：更新最近使用信息；
- `setLocked()`、`clearLocked()`、`isLocked()`：管理原子访问所需的 cache line 锁。

典型的 L1 查询路径是：

```text
L1 Controller
    ↓ lookup(address)
CacheMemory
    ↓
AbstractCacheEntry
    ├── cache line data
    └── coherence state
```

### DirectoryMemory 的主要成员和方法

[`DirectoryMemory`](../../../src/mem/ruby/structures/DirectoryMemory.hh) 是目录控制器使用的 C++ 存储结构。它保存每条 cache line 的目录项，例如共享者集合、owner 和目录状态；通常不保存完整的 cache line 数据。

主要成员包括：

```cpp
AbstractCacheEntry **m_entries;
uint64_t m_size_bytes;
uint64_t m_size_bits;
uint64_t m_num_entries;
uint32_t m_block_size;
const AddrRangeList addrRanges;
RubySystem *m_ruby_system;
```

- `m_entries`：保存目录项数组；
- `m_size_bytes` / `m_size_bits`：描述目录覆盖的地址空间和索引位数；
- `m_num_entries`：目录项数量；
- `m_block_size`：目录按什么 cache block 粒度索引；
- `addrRanges`：目录负责响应的地址范围；
- `m_ruby_system`：所属的 `RubySystem`。

主要方法包括：

```cpp
mapAddressToLocalIdx(address)
isPresent(address)
lookup(address)
allocate(address, new_entry)
deallocate(address)
recordRequestType(requestType)
print(out)
```

- `mapAddressToLocalIdx()`：把物理地址转换成目录数组中的本地索引；
- `isPresent()`：检查地址对应的目录项是否存在；
- `lookup()`：查找目录项；
- `allocate()` / `deallocate()`：分配或释放目录项；
- `recordRequestType()`：记录目录请求类型，用于统计；
- `print()`：输出目录内容，用于调试。

目录查询路径是：

```text
Directory Controller
    ↓ lookup(address)
DirectoryMemory
    ↓
Directory Entry
    ├── directory state
    ├── sharers
    └── owner
```

### CacheMemory 与 DirectoryMemory 的区别

| 项目 | `CacheMemory` | `DirectoryMemory` |
|---|---|---|
| 所属控制器 | L1/L2 cache controller | Directory controller |
| 保存内容 | 本地缓存数据、tag 和权限状态 | sharers、owner 和目录状态 |
| 是否保存完整数据 | 是 | 通常否 |
| 主要索引 | cache set + way + tag | 地址映射到 directory index |
| 核心问题 | “我本地有没有这条 line，能否访问？” | “全系统谁持有这条 line，写请求要通知谁？” |

两者都由 SLICC controller 使用，但它们本身是 C++ 实现的存储结构；SLICC 主要描述 controller 的 coherence 状态机和访问动作。

### DataBlock：一条完整 cache line 的数据

[`DataBlock`](../../../src/mem/ruby/common/DataBlock.hh) 是 Ruby 中表示完整 cache line 数据的 C++ 数据结构。假设 cache line 大小为 64 B，一个 `DataBlock` 就保存这一整条 line 的 64 B 内容，而不是只保存 CPU 某次访问的几个字节。

主要成员包括：

```cpp
uint8_t *m_data;
int m_block_size;
bool m_alloc;
std::deque<uint8_t*> m_atomicLog;
```

- `m_data`：实际的数据数组；
- `m_block_size`：当前数据块大小，通常等于 cache line 大小；
- `m_alloc`：数据空间是否已经分配；
- `m_atomicLog`：原子操作过程中记录的数据变化。

主要方法包括：

```cpp
getByte(whichByte)
setByte(whichByte, data)
getData(offset, len)
setData(data, offset, len)
setData(PacketPtr pkt)
copyPartial(dblk, offset, len)
clear()
realloc(block_size)
```

- `getByte()` / `setByte()`：读取或修改一个字节；
- `getData()`：读取指定偏移和长度的数据；
- `setData()`：写入一段数据，或者把 Packet 中的写数据写入 DataBlock；
- `copyPartial()`：从另一个 DataBlock 复制部分内容；
- `clear()`：清空数据；
- `realloc()`：按新的块大小重新分配数据空间。

`DataBlock` 与 CPU 的 `Packet` 负责的范围不同：

```text
CPU Packet
    表示一次具体的 CPU 访问
    例如：读取 0x1048 的 4 B

DataBlock
    表示完整的 cache line
    例如：保存 0x1040 ~ 0x107f 的 64 B
```

因此，一次读请求可能经历如下过程：

```text
CPU 读取 0x1048 的 4 B
    ↓
Sequencer 保存原始 Packet
    ↓
Ruby protocol 获取完整 DataBlock
    ↓
readCallback()
    ↓
从 DataBlock 的 offset=8 处提取 4 B
    ↓
返回 CPU
```

在 Ruby 中，`DataBlock` 常见于以下位置：

```text
CacheMemory Entry
    └── DataBlock：本地缓存行数据

TBE
    └── DataBlock：正在传输或暂存的缓存行数据

Controller callback
    └── DataBlock：从内存或其他 cache 收到的完整行数据
```

所以，`DataBlock` 是 Ruby 内部保存和传递完整 cache line 数据的容器；它不是一次 CPU 访问对应的 `Packet`，也不负责决定 coherence 状态转换。

**Sequencer 请求表和 TBE 为什么同时存在？** 前者回答“还有哪些 CPU 操作需要返回结果”，后者回答“这条缓存行的协议事务还缺什么条件”。多笔操作可以等待同一行的同一次取数，两个表的条目数因此可以不同。

### 3.3 Entry 和 TBE 都有状态字段，控制器读哪一个？

教学版 MSI 的 [getState() 和 setState()](../../../src/learning_gem5/part3/MSI-cache.sm#L224) 要放在一起读。查询时优先读有效 TBE，其次读有效 Entry，两者都没有则返回 I。转换结束时，`setState()` 把新状态写入所有仍有效的 Entry 和 TBE。

下表跟踪同一个 L1 从读入一行到逐出它的状态变化。假设写升级时还有一个共享者，目录数据先于失效确认到达。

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

### 3.4 目录控制器与主存

L1 只知道自己的权限。要确定其他缓存是否持有副本、写入前应当通知谁，就要查目录。教学版 MSI 的 [DirectoryMemory](../../../src/mem/ruby/structures/DirectoryMemory.hh) 按行保存目录状态、共享者集合和独占持有者（Owner）。目录项本身不保存整行数据。

[目录控制器](07_directory_controller.md) 根据这些记录决定向谁取数。若某个 L1 持有 `M`，主存中的值可能已经过期，目录就要把读请求转发给这个 L1。若需要读写主存，目录将操作提交给内存控制器，由后者负责排队和调度。

## 4. 组件之间怎样传递消息？

### 4.1 哪些队列接入了网络？

架构图里从 L1 连到网络的一条双向线，实际由多条单向通路组成。沿其中一个方向展开，可以看到发送和接收两端各有一个 MessageBuffer。

![控制器之间的单向消息路径](images/ruby/message_path.svg)

- **[MessageBuffer](05_message_buffer.md)** 保存等待处理的消息，记录最早就绪时间，并安排消费者唤醒。消息已经在队列里、已经就绪、已经被控制器处理，是三个不同的时间点。
- **虚拟网络（VNet）** 对不同用途的消息进行逻辑分组。协议可以将请求、转发、响应分开，使解除等待所需的响应有独立的接收通道。分组数量和用途由协议定义。
- **拓扑与路由** 分别决定哪些节点之间有链路、消息经哪些链路到达目的地。控制器依据协议指定目的地，网络负责传送。
- **[SimpleNetwork](../../../src/mem/ruby/network/simple/) 与 [Garnet](../part5/README.md)** 提供不同粒度的传输模型。前者通过交换节点、链路和缓冲区模拟消息传输，后者进一步模拟 flit、虚拟通道、交换仲裁和 credit 流控。

判断一条消息是否经过网络，要看队列两端连接的组件。对照 [L1 队列声明](../../../src/learning_gem5/part3/MSI-cache.sm#L58)、[目录队列声明](../../../src/learning_gem5/part3/MSI-dir.sm#L63)和 [Python 连线](../../../configs/learning_gem5/part3/msi_caches.py#L158)，就能从下表查到每类消息的发送端和接收端。

| VNet | 发送队列 | 接收队列 | 消息 |
|---|---|---|---|
| 0 请求 | L1 的 requestToDir | 目录的 requestFromCache | GetS、GetM、PutS、PutM |
| 1 转发 | 目录的 forwardToCache | L1 的 forwardFromDir | 转发的 GetS、GetM、Inv、PutAck |
| 2 响应 | 目录的 responseToCache | L1 的 responseFromDirOrSibling | Data |
| 2 响应 | L1 的 responseToDirOrSibling | 另一 L1 的 responseFromDirOrSibling | Data、InvAck |
| 2 响应 | L1 的 responseToDirOrSibling | 目录的 responseFromCache | Data |

注意 `PutAck` 和 `InvAck` 的路径不同。前者由目录通过转发网络发给逐出方，后者由失效方通过响应网络直接发给写请求者。`mandatoryQueue`、`requestToMemory` 和 `responseFromMemory` 都是本地队列，不占用 VNet。

#### VNet 的划分在源码中怎样生效？

VNet 是同一 Ruby 网络中的**逻辑通道编号**。教学版 MSI 在 [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py#L66) 中把网络的 VNet 数量设为 3，并在上述 L1、目录队列声明中用 `virtual_network="0/1/2"` 指定各队列所属的通道。

构建协议时，[SLICC 的生成逻辑](../../../src/mem/slicc/symbols/StateMachine.py#L785) 读取这个编号，生成 `setToNetQueue()` 或 `setFromNetQueue()` 调用。运行时，[Network](../../../src/mem/ruby/network/Network.cc#L211) 按节点和 VNet 编号登记收发队列。当前配置使用的 `SimpleNetwork` 在交换节点内部也按编号保存缓冲区，[PerfectSwitch](../../../src/mem/ruby/network/simple/PerfectSwitch.cc#L279) 逐个处理 VNet 并选择对应的输入、输出队列。

例如，L1 发出 `GetM` 时，消息进入标为 VNet 0 的 `requestToDir`，经网络送到目录的 `requestFromCache`。这里的 0 用于选择网络中的队列和处理路径；它不表示额外创建了一张独立的物理网络。`mandatoryQueue` 只连接本地 Sequencer 与 L1，因此无需 VNet 编号。

### 4.2 端口、队列和状态机各自处理什么？

同一笔访问跨过不同接口时，携带的信息也会改变。CPU 侧关心字节地址和访问长度，控制器之间关心哪一行需要什么权限。控制器收到消息后，还要根据来源和本地状态决定触发哪个事件。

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

在本地队列里，[RubyRequest](../../../src/mem/ruby/slicc_interface/RubyRequest.hh) 同时保留两种地址。`m_PhysicalAddress` 与 `m_Size` 指明 CPU 要访问的字节范围，`m_LineAddress` 用于查找缓存行。`m_Type` 记录交给协议的请求类型，`m_pkt` 指向原始 Packet。

### 4.3 目录怎样把 MemoryMsg 交给主存？

1. [目录控制器](../../../src/learning_gem5/part3/MSI-dir.sm#L215) 把 MemoryMsg 放入 `requestToMemory`。
2. [serviceMemoryQueue()](../../../src/mem/ruby/slicc_interface/AbstractController.cc#L265) 读取消息，创建新的 Request 和 Packet，通过内存端口发送。普通 timing 请求若被拒绝，消息保留在队首，等待重试。
3. [recvTimingResp()](../../../src/mem/ruby/slicc_interface/AbstractController.cc#L377) 将返回的 Packet 转成 MemoryMsg，放入 `responseFromMemory`。目录的 `memQueue_in` 根据消息类型触发 `MemData` 或 `MemAck`。

这里创建的 Packet 属于内存侧。CPU 提交的原始 Packet 仍由 Sequencer 保存，因此主存可以传输整行，CPU 只接收自己请求的字节。

## 5. 架构图中的组件怎样运行？

### 5.1 Python、SLICC 和 C++ 怎样协作？

![协议代码如何变成运行中的控制器](images/ruby/build_runtime.svg)

构建 gem5 时，SLICC 编译器根据协议文件中的状态、事件和转换规则生成 C++ 控制器代码。运行仿真时，Python 配置决定创建多少个控制器实例，以及各实例怎样连接队列、缓存和网络。

对照双核拓扑图，A 和 B 使用同一份 [MSI-cache.sm](../../../src/learning_gem5/part3/MSI-cache.sm) 生成的代码，但它们有各自的缓存项和事务表。修改 L1 收到失效请求后的动作要看这份协议文件，修改两个 L1 的网络连接则要看 [msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py)。

### 5.2 消息到达后，谁让控制器继续运行？

组件之间的连线只说明消息能送到哪里。消息何时可用、控制器何时检查队列，由消息的就绪时间和[事件队列](../../../src/sim/eventq.hh)共同决定。gem5 用 tick 表示仿真时间，各组件按自己的时钟域安排事件。

![从消息入队到控制器执行状态转换](images/ruby/controller_wakeup.svg)

以本地 `mandatoryQueue` 为例，Sequencer 放入请求后，L1 控制器通过下面的调用链被唤醒。SLICC 生成的控制器初始化代码会调用 `mandatoryQueue.setConsumer(this)`，使队列的 `m_consumer` 指向该控制器。

```text
Sequencer 调用 mandatoryQueue.enqueue(RubyRequest)
  → MessageBuffer 计算消息的就绪时间 arrival_time
  → 调用 m_consumer->scheduleEventAbsolute(arrival_time)
  → Consumer 将时间对齐到控制器的时钟边沿
  → 为 m_wakeup_event 安排 gem5 EventQueue 事件
  → 事件到期，执行 L1 控制器的 wakeup()
  → mandatory_in 检查 isReady()，通过 peek() 查看 RubyRequest
```

[MessageBuffer::enqueue()](../../../src/mem/ruby/network/MessageBuffer.cc#L287) 把消息放入队列并安排唤醒。[Consumer::scheduleEventAbsolute()](../../../src/mem/ruby/common/Consumer.cc#L61) 对齐时钟并调度事件；事件回调随后进入 [L1 的 mandatory_in](../../../src/learning_gem5/part3/MSI-cache.sm#L409)。`peek()` 只查看队首，状态转换执行 `popMandatoryQueue` 时才会出队。控制器一次唤醒能处理的转换数量还受每周期转换上限约束。

消息已经就绪，控制器也可能暂时无法处理它。处于 `SM_AD` 的 L1 必须先完成自己的写升级，才能处理收到的 `FwdGetM`。这时转发消息留在队首，响应端口仍能接收完成升级所需的数据和确认。更多细节见 [EventQueue 笔记](../part6/01_event_queue.md)。

<a id="source-index"></a>

## 6. 源码速查

对照架构图阅读源码时，可以从下表选择入口。成员变量和实现细节收在折叠区，首次阅读可直接看[读未命中示例](#read-path)。

| 想弄清的问题 | 优先查看 |
|---|---|
| 系统创建了哪些组件，各有几个，端口接到哪里？ | Python 层次配置与运行目录的 `config.ini`，重点看对象路径、端口对端和时钟域 |
| CPU 请求如何进入 Ruby，又怎样返回？ | [RubyPort.cc](../../../src/mem/ruby/system/RubyPort.cc) 和 [Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc) |
| 哪个控制器可以授予权限、发送消息或结束事务？ | [教学版 MSI](../../../src/learning_gem5/part3/) 与[其他协议](../../../src/mem/ruby/protocol/)中的状态、输入端口、转换和动作 |
| 数据、权限和未完成进度分别放在哪里？ | 协议定义的 Entry、TBE 与 [Ruby 存储结构](../../../src/mem/ruby/structures/) |
| 消息为什么还没有被接收端处理？ | [MessageBuffer.cc](../../../src/mem/ruby/network/MessageBuffer.cc)、[网络实现](../../../src/mem/ruby/network/)和接收控制器的输入端口 |

<details>
<summary>展开查看系统配置、端口、缓存、事务表和队列的成员说明</summary>

### 系统与端口

| 组件 | 主要职责 | 与其他组件的关系 |
|---|---|---|
| [System](../../../src/sim/system.hh) | 描述被模拟系统的全局属性，包括物理地址范围、缓存行大小和内存访问模式 | 为处理器、内存及设备提供共同的系统上下文 |
| CPU | 执行指令，发出取指、读写和地址翻译相关的访存请求 | 通过端口连接缓存层次，接收数据或操作完成响应 |
| I/O 设备与 DMA | 设备提供外设功能。支持直接内存访问（DMA）的设备可以自行发起访存 | CPU 可通过设备寄存器控制设备。DMA 的连接位置和一致性要求由平台配置决定 |
| I/O 互连与桥接 | 按地址范围转发设备访问，衔接不同的端口和总线 | 连接处理器侧与设备侧。具体平台可以与内存互连共用部分通路 |
| [Classic](../../../src/mem/cache/) | 用缓存对象和互连建立缓存层次，常用一致性交叉开关传递探测请求 | 缓存处理命中、未命中、替换及一致性探测 |
| [Ruby](../../../src/mem/ruby/) | 用协议状态机描述缓存权限和数据如何在多个参与者之间转移 | 控制器通过消息网络协作，由内存侧端点连接主存 |
| [内存控制器](../../../src/mem/mem_ctrl.hh)与存储介质 | 控制器排队并调度读写，介质模型描述存储组织和访问时序 | 接收内存侧请求，返回数据或完成响应。简化模型也可以将这些职责合并 |

- **Python 配置与 SimObject** 决定创建哪些对象、各有多少个、参数如何设置以及端口怎样连接。实例化时，gem5 根据配置建立对应的 C++ 仿真对象。
- **[Port](../../../src/mem/port.hh) 与 [Packet](../../../src/mem/packet.hh)** 分别描述通信接口和经过接口的访存事务。Packet 携带命令、地址、长度及相关数据。timing 接口允许接收方暂时拒绝请求，稍后通知发送方重试。
- **时钟域与[事件队列](../../../src/sim/eventq.hh)** 决定组件何时运行。全局仿真时间以 tick 表示，各组件根据自己的时钟周期安排事件。图上的一条箭头可以跨越多个周期。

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

### mandatoryQueue 何时出队？

Sequencer 根据控制器的 `mandatoryQueueLatency()` 设置入队延迟。[MSI 的本地输入端口](../../../src/learning_gem5/part3/MSI-cache.sm#L409) 用 `isReady(clockEdge())` 检查就绪情况，再通过 `peek` 查看队首消息。具体转换中的 `popMandatoryQueue` 才会移除消息。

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

</details>

<a id="read-path"></a>

## 7. 例子：CPU 读 4 B，主存为什么返回 64 B？

回到上一章中核 0 第一次读 X 的时刻。假设 X 占 4 B，起始物理地址是 `0x1048`，缓存行大小是 64 B。X 所在行从 `0x1040` 开始，行内偏移为 `0x1048 − 0x1040 = 8`。A 和目录对这一行都处于 `I`，A 的目标组有空路，事务表也有空位。图中 A 与目录之间的消息经过 Ruby 网络，目录与主存之间的读写经过内存端口。

![一次读未命中 · CPU 请求 4 B，主存返回 64 B](images/ruby/read_miss.svg)

沿图看三个位置，就能解释两端的长度为什么不同。

1. **Sequencer 保存原始请求。** 它按行地址 `0x1040` 登记请求，原始 Packet 保留了 CPU 要读的地址 `0x1048` 和长度 4 B。
2. **L1 申请整行的读权限。** A 没有这一行，于是预留 Entry、分配 TBE，发出 `GetS`。此时本地请求已经出队，TBE 记录 A 正在等数据。目录通过内存端口另发一笔 64 B 的读请求。
3. **Sequencer 取出 4 B。** A 收到数据后填入整行、释放 TBE，并回调 Sequencer。Sequencer 根据原始 Packet 取出行内偏移 8～11 的四个字节，经 RubyPort 返回给核 0。

如果核 0 随后再读 X，且 A 仍持有这条 `S` 行，图中从 A 到目录、再到主存的往返都可以省去。CPU 仍通过同一个 Sequencer 得到这 4 B。

## 8. Classic 和 Ruby 有什么区别？

回看刚才的读请求，CPU 只要 4 B，缓存却要取回整行。Classic 和 Ruby 都能模拟这样的读未命中，也都能模拟多核缓存一致性。两者的区别在于如何描述一致性规则，以及如何追踪一次访问经过的组件。

| 对比项 | Classic（常见的一致性缓存层次） | Ruby（以本章的教学 MSI 为例） |
|---|---|---|
| CPU 请求入口 | CPU 通过端口把 `Packet` 发给缓存 | `RubyPort` 接收 `Packet`，由 `Sequencer` 将请求交给缓存控制器 |
| 一致性规则 | C++ 缓存代码根据缓存块的可读、可写、脏等标志和未完成请求处理访问与探测 | SLICC 显式定义稳定态、瞬态、事件和动作，例如收到失效确认后如何改变状态 |
| 如何找到其他副本 | `CoherentXBar` 向相关端口发起探测，可用 `SnoopFilter` 缩小探测范围 | 目录记录共享者和独占持有者，按协议向相应控制器发送消息 |
| 如何分析等待时间 | 关注缓存访问延迟、未命中状态寄存器（MSHR）占用、交叉开关争用和探测延迟 | 可逐条跟踪协议消息在 `MessageBuffer` 和网络中的等待，以及控制器等待数据或确认的时间 |

如果想比较缓存容量或相联度对未命中率的影响，可以先从 Classic 的 [Cache](../../../src/mem/cache/cache.cc) 和 [CoherentXBar](../../../src/mem/coherent_xbar.cc) 入手。如果关心开篇的问题，想知道目录数据和失效确认谁先到、写请求还要等多久，Ruby 的协议状态和消息记录可以直接用来分析这两条路径。

下一章进入 [SLICC](03_slicc.md)，回到[读未命中示例](#read-path)，看看 L1 控制器怎样识别 `Load` 事件、发出 `GetS` 并从 `I` 进入 `IS_D`。
