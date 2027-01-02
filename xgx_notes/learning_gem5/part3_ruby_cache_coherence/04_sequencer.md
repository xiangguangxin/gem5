# 04 · Sequencer 如何管理未完成请求

[目录](README.md) · [上一章 · SLICC](03_slicc.md) · [Sequencer.cc](../../../src/mem/ruby/system/Sequencer.cc)

假设核 A 在第一次读返回前，又向同一缓存行提交一次读和一次写。CPU 提交了三个 Packet，L1 最初只看到一条请求。理解其中的数量差异，需要跟踪 Sequencer 的请求表。

## 接收、登记与发出

![Sequencer 如何接收普通可缓存请求](images/sequencer/dispatch.svg)

这张图只涵盖普通可缓存读写。[makeRequest](../../../src/mem/ruby/system/Sequencer.cc#L951) 先检查在途数量，再把 Packet 分类。`primary_type` 保存原访问语义，`secondary_type` 表示交给控制器的操作类型。普通读写的两种类型通常一致。

[insertRequest](../../../src/mem/ruby/system/Sequencer.cc#L308) 以行地址索引 `m_RequestTable`。每个队列元素保存 Packet、两种类型和发出周期。`m_outstanding_count` 按登记的请求计数，同一行可以占多个名额。L1 的 TBE 则跟踪一行的协议事务及其确认数。

[issueRequest](../../../src/mem/ruby/system/Sequencer.cc#L1090) 构造 RubyRequest，关联原始 Packet，按控制器给出的 mandatoryQueue 延迟入队。普通同地址请求已入表时，内部的 Aliased 会被转换成对外的 Issued。锁定读改写在入表前就可能返回 Aliased，调试时应检查返回位置。

## 用两读一写追踪请求表

![m_RequestTable 按缓存行地址组织请求](images/sequencer/request_table.svg)

假设行大小为 64 B，三个请求均在第一次回调前被接收，初始为 I，期间没有其他核竞争。

| 动作 | 行 0x1200 的队列 | L1 看见的请求 |
|---|---|---|
| 读 0x1200 | R1 | 发出 Load |
| 读 0x1208 | R1、R2 | 等待首笔读返回 |
| 写 0x1204 | R1、R2、W | 仍等待读返回 |
| readCallback | W | 先完成两次读，再发出 Store |
| writeCallback | 空 | 已取得写权限，完成 W |

![同一行的两读一写如何完成](images/sequencer/callbacks.svg)

[readCallback](../../../src/mem/ruby/system/Sequencer.cc#L598) 顺序处理可由本次数据满足的读。遇到写时，`processReadCallback` 重新发出该写并停止本次遍历。此时 X 为 S，L1 发 GetM 申请升级。即使 W 的地址落在刚返回的行内，读权限也不足以执行写。

### 把顺序改成读、写、读会怎样？

仍让三笔都在首次回调前入表，改为对同一字的 `R1 → W → R2`。初值为 0，W 要写入 1。假设都是普通读写，没有其他核访问。

- 首次读回调只能完成 R1，得到 0。遍历到 W 就要发起写请求。若跳过 W 顺便完成 R2，R2 就会读到旧值。
- 取得写权限后，写回调按队列顺序先把 1 写进 DataBlock，再从更新后的 DataBlock 满足 R2。R2 得到 1，无须单独发送 GetS。

两组例子都可以只向 L1 提交一次 Load 和一次 Store。判断一笔读看见哪个值，关键在于它处于写操作之前还是之后。这里的顺序指同一个 Sequencer 对同一行的登记顺序。

## 返回数据与重新接收请求

- [writeCallback](../../../src/mem/ruby/system/Sequencer.cc#L467) 在控制器授予写权限后处理队首及后续可满足的请求。
- [hitCallback](../../../src/mem/ruby/system/Sequencer.cc#L699) 按行内偏移和长度复制字节。普通读从 DataBlock 填入 Packet，普通写把 Packet 的数据写入 DataBlock。
- [RubyPort](../../../src/mem/ruby/system/RubyPort.cc#L617) 根据保存的端口信息返回响应。若先前因容量不足拒绝了请求，普通 CPU 端口会收到重试通知，由上游重新提交。RubyTester 的配置显式启用了 `no_retry_on_stall`。

## 请求长期未完成时查哪里

[Sequencer::wakeup](../../../src/mem/ruby/system/Sequencer.cc#L228) 按 `deadlock_threshold` 检查在途请求年龄。超时报告提供排查起点。先按块地址找到队首，再查 L1 是否已触发 Load 或 Store。若未触发，检查 [MessageBuffer](05_message_buffer.md) 的队首和唤醒时间。若已进入瞬态，检查所缺的数据、确认和发送方。

## Sequencer 的主要成员

`Sequencer` 继承自 [`RubyPort`](../../../src/mem/ruby/system/RubyPort.hh#L69)。`RubyPort` 提供 CPU 侧端口、内存侧端口和重试机制；`Sequencer` 在此基础上增加请求登记、协议请求发出、完成回调和 deadlock 检查。

### 请求表与请求计数

```cpp
std::unordered_map<Addr, std::list<SequencerRequest>>
    m_RequestTable;
std::unordered_map<uint64_t, SequencerRequest>
    m_UnaddressedRequestTable;
```

这两个表都保存尚未完成的请求，但索引方式不同。

| 成员 | key | value | 用途 |
|---|---|---|---|
| `m_RequestTable` | cache line 地址 `Addr` | 同一行上的 `SequencerRequest` 列表 | 普通有地址的读、写和原子访存 |
| `m_UnaddressedRequestTable` | 唯一 transaction ID | 一个 `SequencerRequest` | 没有普通 cache line 地址的特殊请求 |

普通请求用地址作为 key，是因为多个 CPU 请求可能落在同一条 cache line 上。它们可以共享一次 Ruby coherence 事务，但仍要分别保留原始 `Packet`，因此 value 是 `list`。无地址请求不能按 cache line 地址进行别名判断，使用递增的 `m_unaddressedTransactionCnt` 生成独立 ID，因此每个 ID 对应一个请求。

```cpp
int m_outstanding_count;
int m_max_outstanding_requests;
```

`m_outstanding_count` 是两个请求表中尚未完成请求的总数，不等于 `m_RequestTable.size()`：同一个地址的列表中可能有多笔请求。`m_max_outstanding_requests` 是容量上限；达到上限时，`makeRequest()` 返回 `RequestStatus_BufferFull`，CPU 侧以后通过 retry 重新提交。

### Ruby 系统、L1 数据 cache 与控制参数

```cpp
RubySystem *m_ruby_system;
CacheMemory *m_dataCache_ptr;
Cycles m_data_cache_hit_latency;
Cycles m_inst_cache_hit_latency;
Cycles m_deadlock_threshold;
```

- `m_ruby_system`：指向所属的 `RubySystem`，用于协议类型、全局配置等信息。
- `m_dataCache_ptr`：指向顶层数据 cache，Sequencer 可以在请求进入协议前检查本地 cache。
- `m_data_cache_hit_latency` / `m_inst_cache_hit_latency`：顶层数据和指令 cache 的命中延迟。
- `m_deadlock_threshold`：请求允许等待的最大周期数，超过后触发 deadlock 检查报告。

### 失效和调试状态

```cpp
int m_num_pending_invs;
PacketPtr m_cache_inv_pkt;
bool m_deadlock_check_scheduled;
int m_coreId;
```

`m_num_pending_invs` 和 `m_cache_inv_pkt` 用于处理需要等待 cache invalidation 完成的操作；`m_deadlock_check_scheduled` 记录 deadlock 检查事件是否已经安排；`m_coreId` 用于在有多个 sequencer 的配置中标识所属 core。

## Sequencer 的主要方法

### 请求进入与发出

```cpp
RequestStatus makeRequest(PacketPtr pkt);
RequestStatus insertRequest(PacketPtr pkt,
                            RubyRequestType primary_type,
                            RubyRequestType secondary_type);
void issueRequest(PacketPtr pkt, RubyRequestType type);
```

这是 CPU 请求进入 Ruby 的主路径：

```text
CPU Packet
    → makeRequest()
    → 判断 Load/Store/LLSC/原子/TLBI 等类型
    → insertRequest()
    → issueRequest()
    → mandatoryQueue
    → L1 controller
```

- `makeRequest()` 是入口。它检查 outstanding 容量，把 gem5 `Packet` 分类为 `RubyRequestType`，并处理锁定访问、LL/SC、原子访问和无地址请求。
- `insertRequest()` 把请求放进合适的请求表，记录原始 Packet、请求类型和发起时间，并处理同一 cache line 上的 alias/coalescing。
- `issueRequest()` 构造 `RubyRequest`，把它关联到原始 Packet，并放入本地 L1 controller 的 `mandatoryQueue`。

### Sequencer 与 RubyRequest 的关系

`RubyRequest` 是 `Sequencer` 为 CPU 访存请求创建的 Ruby 侧请求描述对象。它不是另一个独立的请求管理器，而是由 `Sequencer` 构造后交给 L1 controller 处理。

```text
CPU Packet
    ↓
Sequencer
    ├── 将原始 Packet 保存到 m_RequestTable
    └── 构造 RubyRequest
            ↓
       mandatoryQueue
            ↓
       L1 controller
```

两者的职责不同：

| 对象 | 所在侧 | 主要职责 |
|---|---|---|
| `Packet` | CPU/gem5 侧 | 表示 CPU 的原始访存请求和返回数据 |
| `Sequencer` | CPU 与 Ruby 之间 | 转换请求、跟踪 outstanding request、保存原始 Packet、处理完成回调 |
| `RubyRequest` | Ruby controller 侧 | 描述交给 coherence protocol 的 cache line 请求 |

`RubyRequest` 通常包含以下信息：

```cpp
m_PhysicalAddress  // CPU 实际访问的地址
m_LineAddress      // 对齐后的 cache line 地址
m_Size             // 访问大小
m_Type             // LD、ST、IFETCH 等 Ruby 请求类型
m_pkt              // 指向原始 Packet
```

例如 CPU 读取地址 `0x1048` 的 4 B，假设 cache line 大小为 64 B：

```text
CPU Packet:
    address = 0x1048
    size    = 4
    type    = ReadReq

Sequencer:
    m_RequestTable[0x1040] 保存原始 Packet

RubyRequest:
    m_PhysicalAddress = 0x1048
    m_LineAddress     = 0x1040
    m_Size            = 4
    m_Type            = LD
```

这里 `0x1048` 是 CPU 实际访问的地址，`0x1040` 是该请求所在 cache line 的起始地址。L1 controller 通常使用 `m_LineAddress` 查找或分配 cache line；请求完成后，Sequencer 再使用请求表中保存的原始 Packet，提取 CPU 所需的字节并返回结果。

因此可以把它们概括为：

```text
Packet      = CPU/gem5 侧的请求
RubyRequest = Ruby coherence protocol 侧的请求描述
Sequencer   = 两者之间的转换器和生命周期管理者
```

### mandatoryQueue、mandatory_in 与 m_prio_heap

在 MSI 协议中，L1 controller 通常通过下面的 SLICC 声明接收来自 Sequencer 的请求：

```slicc
in_port(mandatory_in, RubyRequest, mandatoryQueue)
```

这里的三个名字表示不同层次的对象：

| 名称 | 含义 |
|---|---|
| `mandatoryQueue` | 实际的 `MessageBuffer` 对象，保存等待 L1 controller 处理的消息 |
| `mandatory_in` | L1 controller 侧的 SLICC 输入端口，通过它读取 `mandatoryQueue` |
| `m_prio_heap` | `MessageBuffer` 内部保存正常待处理消息的数据结构 |

它们的关系是：

```text
Sequencer
    ↓ enqueue(RubyRequest)
mandatoryQueue（MessageBuffer）
    └── m_prio_heap
          └── MsgPtr → RubyRequest
                ↑
        mandatory_in（L1 controller 输入接口）
```

`mandatory_in` 不是另一个独立队列，而是 L1 controller 读取 `mandatoryQueue` 的输入接口；`mandatoryQueue` 才是 `MessageBuffer` 对象。`MessageBuffer` 的主消息容器是：

```cpp
std::vector<MsgPtr> m_prio_heap;
```

虽然底层类型是 `vector`，但它通过堆操作维护成 priority heap。正常入队的 `RubyRequest` 会被包装为消息指针并放入 `m_prio_heap`，队首消息通常是当前最早可处理的消息。

L1 controller 在 SLICC 中使用输入接口，而不是直接访问 `m_prio_heap`：

```slicc
if (mandatory_in.isReady(clockEdge())) {
    peek(mandatory_in, RubyRequest) {
        // 查看队首 RubyRequest
    }
    mandatory_in.dequeue(clockEdge());
}
```

这些操作对应的含义是：

- `isReady()`：检查 `m_prio_heap` 队首消息的 ready time 是否已经到达当前仿真时间；
- `peek()`：查看队首消息，但不删除它，底层对应 `MessageBuffer::peek()`；
- `dequeue()`：请求处理完成后移除队首消息，底层对应 `MessageBuffer::dequeue()`。

消息的处理过程可以展开为：

```text
Sequencer::issueRequest()
    ↓
mandatoryQueue->enqueue(RubyRequest)
    ↓
MessageBuffer::m_prio_heap
    ↓ 到达 ready time
mandatory_in.isReady()
    ↓
peek(mandatory_in, RubyRequest)
    ↓
L1 controller 执行状态转换
    ↓
mandatory_in.dequeue()
```

`MessageBuffer` 还包含其他用于异常等待状态的结构：

```cpp
m_stall_msg_map
m_deferred_msg_map
```

`m_stall_msg_map` 保存因对应 cache line 正忙而暂时阻塞的消息；`m_deferred_msg_map` 保存延迟入队、尚未正式进入主队列的消息。它们不是 `mandatory_in` 正常读取的主队列。通常可以把 `mandatory_in` 读取路径简化为：

```text
mandatory_in
    → mandatoryQueue
    → m_prio_heap.front()
    → MsgPtr
    → RubyRequest
```

不过，`m_prio_heap` 是 `MessageBuffer` 的内部实现细节，SLICC controller 通过 `isReady()`、`peek()` 和 `dequeue()` 这些抽象接口访问消息，而不是直接操作该成员。

#### `mandatory_in` 到底是什么？

`mandatory_in` 是 L1 cache controller 在 SLICC 协议中声明的输入端口名称。它不是一个独立的 C++ 类，也不是另一个消息队列，而是 controller 侧读取 `mandatoryQueue` 的接口。

```slicc
in_port(mandatory_in, RubyRequest, mandatoryQueue)
```

这条声明可以拆成三部分：

```text
mandatory_in   = 输入端口的名字
RubyRequest    = 该端口接收的消息类型
mandatoryQueue = 该端口绑定的 MessageBuffer
```

因此，完整的数据路径是：

```text
Sequencer
    ↓ enqueue(RubyRequest)
mandatoryQueue（MessageBuffer）
    ↓
mandatory_in（L1 controller 输入端口）
    ↓
L1 controller 状态机
```

L1 controller 通过 `mandatory_in` 检查和处理请求：

```slicc
if (mandatory_in.isReady(clockEdge())) {
    peek(mandatory_in, RubyRequest) {
        // 查看队首 RubyRequest
    }

    mandatory_in.dequeue(clockEdge());
}
```

这里的三个操作分别表示：

- `isReady()`：判断队首消息是否已经到达可处理时间；
- `peek()`：查看队首消息，但不从队列中删除；
- `dequeue()`：请求处理完成后删除队首消息。

因此，`mandatory_in` 可以理解为 L1 controller 的“消息输入接口”，而不是消息本身：

```text
mandatoryQueue = 存储 RubyRequest 的队列
mandatory_in   = L1 controller 读取该队列的接口
RubyRequest    = 队列中传递的消息
```

### 完成回调

```cpp
void readCallback(Addr address, DataBlock& data, ...);
void writeCallback(Addr address, DataBlock& data, ...);
void atomicCallback(Addr address, DataBlock& data, ...);
void unaddressedCallback(Addr request_id, RubyRequestType type, ...);
```

这些方法由 Ruby controller 在协议事务完成时调用：

- `readCallback()`：数据可读后处理等待该 cache line 的读请求；
- `writeCallback()`：取得写权限后处理写请求和随后可满足的读请求；
- `atomicCallback()`：完成原子读改写或协议支持的原子操作；
- `unaddressedCallback()`：完成无地址请求。

这里的“回调”容易产生一个误解：这些函数虽然是 `Sequencer` 的成员函数，但调用者不是 `Sequencer` 自己，而是完成了 coherence 事务的 L1 controller。也就是说，controller 持有或能够访问对应的 Sequencer，在事务完成时直接调用：

```cpp
sequencer->readCallback(address, data, ...);
sequencer->writeCallback(address, data, ...);
```

因此，“controller 通知 Sequencer”并不是向另一个独立模块发送一条新的网络消息，而是对 Sequencer 对象执行一次成员函数调用。

```text
CPU
 │ 提交 Packet
 ▼
Sequencer
 │ 登记原始 Packet，构造 RubyRequest
 │ 放入 L1 controller 的 mandatoryQueue
 ▼
L1 controller
 │ 执行 MSI/MESI 等 coherence 状态机
 │ 获取数据、写权限，等待确认
 ▼
调用 Sequencer::readCallback()
或调用 Sequencer::writeCallback()
 │
 │ 根据原始 Packet 完成 CPU 侧交付
 ▼
CPU
```

controller 和 Sequencer 的职责不同。controller 主要知道“这条 cache line 的协议事务已经完成”，例如数据已经返回、写权限已经取得；Sequencer 则保留 CPU 侧的具体请求信息，例如原始 `Packet`、精确地址、访问长度、请求类型和响应端口。

例如 controller 取得的是完整的 64 B `DataBlock`：

```text
DataBlock: 0x1000 ~ 0x103f
```

但 CPU 原始请求可能只是地址 `0x1008`、长度 `4 B`。controller 负责取得整条 cache line，`readCallback()` 则根据 `m_RequestTable` 中保存的原始 Packet，从 DataBlock 中提取 `0x1008 ~ 0x100b`，然后通过 `RubyPort` 返回 CPU。

写请求也类似。controller 先通过协议将 L1 从共享状态升级到可写状态，例如从 `S` 变为 `M`；取得写权限后调用 `writeCallback()`。该回调再把原始 Packet 中的写数据写入 DataBlock，并完成 CPU 请求。

因此可以这样理解：

```text
controller：coherence 协议事务完成了
Sequencer：根据保存的 CPU 请求完成最终交付
```

它们随后通常进入：

```cpp
void hitCallback(SequencerRequest* srequest, DataBlock& data, ...);
```

`hitCallback()` 是请求完成的核心处理函数，负责根据原始 Packet 的地址和长度从整条 `DataBlock` 中取出对应字节、写入返回数据、生成 CPU 响应、更新延迟统计，并从请求表移除已完成请求。

```cpp
bool processReadCallback(SequencerRequest& seq_req,
                         DataBlock& data, ...);
```

`processReadCallback()` 处理一次数据返回时能否满足队列中的读请求。如果队列中遇到仍需写权限的写请求，它会停止继续满足后面的请求，并重新发出写请求，以保持同一 Sequencer 上的访问顺序。

### 查询、重试与 deadlock 检查

```cpp
bool empty() const;
int outstandingCount() const;
bool isDeadlockEventScheduled() const;
void descheduleDeadlockEvent();
void wakeup();
```

- `empty()`：判断两个请求表是否都为空；
- `outstandingCount()`：返回未完成请求总数；
- `isDeadlockEventScheduled()` / `descheduleDeadlockEvent()`：管理 deadlock 检查事件；
- `wakeup()`：检查最老的 outstanding request 是否超过 `m_deadlock_threshold`。

### cache eviction 与 functional access

```cpp
void evictionCallback(Addr address);
int functionalWrite(Packet *func_pkt);
void invL1();
void invL1Callback();
```

- `evictionCallback()`：处理 L1 cache 行逐出后的通知；
- `functionalWrite()`：执行不经过正常 timing/coherence 流程的 functional write；
- `invL1()` / `invL1Callback()`：发起并完成 L1 失效操作。

### 统计与调试

```cpp
void resetStats();
void collateStats();
void recordRequestType(SequencerRequestType type);
void print(std::ostream& out) const;
```

这些方法用于清理、汇总和输出 Sequencer 统计信息。类中还提供多组 Histogram getter，用于访问总延迟、hit/miss 延迟、请求类型延迟，以及 issue、forward、response 各阶段的延迟统计。

## 成员和方法如何配合

以一笔普通读请求为例：

1. `makeRequest()` 检查 `m_outstanding_count` 和请求类型。
2. `insertRequest()` 将请求放入 `m_RequestTable[line_addr]`，并增加 outstanding 计数。
3. `issueRequest()` 创建 `RubyRequest`，放入 L1 的 `mandatoryQueue`。
4. L1 controller 执行 MSI/MESI 等 coherence 状态转换。
5. controller 通过 `readCallback()` 返回数据。
6. `hitCallback()` 从 `DataBlock` 复制 CPU 所需的字节，返回原始 Packet，并删除请求表项。
7. outstanding 计数减少；如果请求表为空，则该 Sequencer 不再有未完成请求。

需要特别区分两类状态：`m_RequestTable` 记录“哪些 CPU 操作还没有返回”，L1 controller 的 TBE 记录“这条 cache line 的 coherence 事务还缺哪些数据、确认或权限”。一笔协议事务可以服务多笔请求，因此二者的条目数量和生命周期并不相同。
