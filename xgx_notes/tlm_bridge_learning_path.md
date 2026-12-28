# gem5 × SystemC TLM Bridge 学习路径

从一笔 64 字节读请求开始，沿着日志找到代码，再把流量发生器替换成自己的 SystemC 设备。最终目标是能独立解释并调试两条路径：CPU 写 NPU 寄存器，NPU 主动读写 gem5 内存。

**第一次学习建议先做第 1～3 关。** 把 [配套实验](learning_gem5/experiments/tlm_bridge_loopback.py) 和 [桥接原理笔记](learning_gem5/part6/gem5_systemc_tlm_bridge.md) 分别打开。前者用来跑实验，后者按需查阅。所有命令从 gem5 仓库根目录执行。

| 关卡 | 要回答的问题 | 学完留下什么 |
|---|---|---|
| 1. 跑通双桥 | 一笔读经过哪些对象？ | 一张端口接线图和一份基准日志 |
| 2. 跟踪请求 | 地址、命令和数据指针怎样跨过桥？ | 一张 Packet 与 payload 字段表 |
| 3. 跟踪响应 | 桥怎么找到原请求？ | 第一笔读的四阶段时序 |
| 4. 修改延迟 | 谁推进时间，谁唤醒回调？ | 两组延迟对照结果 |
| 5. 制造背压 | 请求被拒后，谁保留它？ | 一次重试的因果链 |
| 6. 接入 NPU | 如何让 SC 分别充当目标和发起方？ | RAM、DMA 和寄存器联调方案 |

## 1. 跑通双桥，认清端口

先看 [TlmBridge.py](../src/systemc/tlm_bridge/TlmBridge.py#L35) 和 [实验接线](learning_gem5/experiments/tlm_bridge_loopback.py)。实验把两座桥的 TLM socket 直接相连，让一笔读穿过两套协议。无需额外安装 DRAMSys。

```text
gem5                     SystemC / TLM                          gem5

PyTrafficGen ──Packet──▶ Gem5ToTlmBridge32 ──payload──▶ TlmToGem5Bridge32 ──Packet──▶ SimpleMemory
    gen                  g2t                            t2g                          mem
    ◀────────────────────────────── 响应沿原路返回 ──────────────────────────────────────┘
```

这里用两座桥是为了把请求送回 gem5 内存。实际接入一个 SC 寄存器目标时，请求和响应共用一座桥。后缀 32 是 socket 位宽，实验仍然可以传输 64 字节。

### 建立基准

先检查已有构建。若使用其他 ISA，请对应修改下面的 `GEM5` 和构建配置路径。

```bash
GEM5=build/X86/gem5.opt
LAB=xgx_notes/learning_gem5/experiments/tlm_bridge_loopback.py
grep -E '^(HAVE_SYSTEMC|USE_SYSTEMC)=' build/X86/gem5.build/config
"$GEM5" --debug-help | grep -E 'TlmBridge|TrafficGen'
```

本地构建的两个 SystemC 配置均为 `y`。[SConscript](../src/systemc/tlm_bridge/SConscript#L29) 中可以看到编译开关和调试标志。接下来在同一个 Bash 终端运行，输出存到临时目录，后续各关继续使用这些变量。

```bash
OUT=$(mktemp -d)
echo "$OUT"
run_bridge_lab() {
    local name="$1"
    shift
    "$GEM5" -d "$OUT/$name" --debug-flags=TrafficGen,TlmBridge,Event \
        --debug-file=trace.log "$LAB" "$@" || return 1
    grep -E 'gen\.(numPackets|numRetries|bytesRead|avgReadLatency)|mem.numReads::total' \
        "$OUT/$name/stats.txt"
}
run_bridge_lab base
grep -E 'getNextPacket|pec\.wrapped_function_event' "$OUT/base/trace.log" | head -10
```

`simulate() limit reached` 是预期退出原因。脚本每 50,000 tick 发一次读，仿真在 525,000 tick 截止。基准配置下第十笔读在 510,000 tick 返回。先核对 `gen.numPackets = 10`、`gen.bytesRead = 640`、`gen.numRetries = 0`。

**自测**：为什么 g2t 的 gem5 端是 ResponsePort，TLM 端却是 InitiatorSocket？用一句话说出它分别从谁接收请求、向谁发起请求。再打开 `$OUT/base/config.ini` 搜索 `g2t` 和 `t2g`，核对连接。

## 2. 从第一笔读跟进 C++，追踪请求

![gem5 发起请求时桥内的数据流](Gem5ToTlmBridge.png)

先跟踪日志中 `r to addr 0, size 64` 这一笔。第一遍只走 Timing 模式下接收成功的分支。每到一个函数，先判断下一步是普通函数调用，还是排入事件队列后返回。

| 次序 | 从这里读 | 重点观察 |
|---|---|---|
| 1 | [BridgeResponsePort::recvTimingReq](../src/systemc/tlm_bridge/gem5_to_tlm.hh#L129) | 端口怎样把 Packet 转给桥对象 |
| 2 | [Gem5ToTlmBridge::recvTimingReq](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L381) | 哪个条件会返回 false，哪一行发出 BEGIN_REQ |
| 3 | [packet2payload](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L130) | 找到地址、长度、读命令、数据指针和 Gem5Extension 的赋值 |
| 4 | [TlmToGem5Bridge::nb_transport_fw](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L348) | 对端如何检查参数，再用 PEQ 安排回调 |
| 5 | [peq_cb](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L331) → [handleBeginReq](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L251) | TLM_ACCEPTED 已经返回，gem5 内存此刻才要收到请求 |
| 6 | [payload2packet](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L109) | 有 Gem5Extension 时复用哪个对象？何时才会 new Packet？ |

**动手画一张表。** 先自己填，再对照以下结果。

| 字段 | g2t 收到的 Packet | TLM payload | t2g 送出的 Packet |
|---|---|---|---|
| 访问地址 | 0x0 | 0x0 | 0x0 |
| 长度 | 64 B | 64 B | 64 B |
| 命令 | ReadReq | TLM_READ_COMMAND | ReadReq |
| 缓冲区 | gem5 提供 | data_ptr 指向原缓冲区 | 复用原包及其缓冲区 |

本实验容易漏掉一个分支。g2t 给 payload 附加了 [Gem5Extension](../src/systemc/tlm_bridge/sc_ext.hh)，所以 t2g 可以取回原 Packet。到第 6 关换成独立 SC DMA 时，payload 通常没有该扩展，t2g 才会新建 Request 和 Packet，并用 `dataStatic()` 引用 SC 缓冲区。

**过关标准**：能解释为什么第一笔访问地址是 0，数据指针仍可以有效。前者是模拟系统里的地址，后者是运行仿真程序的主机内存指针。

## 3. 从内存回到发起方，补全四阶段

![SystemC 发起请求时桥内的数据流](TlmToGem5Bridge.png)

这张图以 t2g 为中心。双桥实验中，左侧发起方由 g2t 充当。先把日志缩小到基准实验的两个时刻。

```bash
grep -E '^ *(50000|60000):' "$OUT/base/trace.log" | grep -E 'getNextPacket|mem\.|pec\.'
```

| 基准时间 | TLM 阶段 | 调用方向 | 读源码时要找的动作 |
|---|---|---|---|
| 50,000 tick | BEGIN_REQ | g2t → t2g | g2t 发起读，t2g 把请求放进 PEQ |
| 50,000 tick | END_REQ | t2g → g2t | 内存接收成功，[sendEndReq](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L195) 通知 g2t 释放请求通道 |
| 60,000 tick | BEGIN_RESP | t2g → g2t | [recvTimingResp](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L511) 弹出 TlmSenderState，找回 payload 并发回状态 |
| 60,000 tick | END_RESP | g2t → t2g | [pec](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L220) 用 packetMap 找回包，上游接收后结束响应并清理关联 |

日志能看到两次 `pec` 的安排和执行。表中的阶段名来自对应代码路径，当前 `TlmBridge` 调试标志只覆盖少数位置。若要逐笔核对，在 [nb_transport_bw](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L560) 和 `pec()` 处观察 `phase`、`&trans` 和 `curTick()`。同一笔事务的两次回调应能关联到同一 payload。

**自测**：如果 A 已经 END_REQ，数据还没返回，可以接收 B 吗？可以。此时 `blockingRequest` 已清空，A 的 `packetMap` 记录仍在。找到响应完成后删除该记录的语句，再看 [sc_mm.cc](../src/systemc/tlm_bridge/sc_mm.cc#L49) 如何复用 payload。不要把回收 payload 和释放读写缓冲区当作同一个操作。

## 4. 只改内存延迟，定位时间推进的位置

```bash
run_bridge_lab slow --latency=20ns
grep 'pec.*executed' "$OUT/slow/trace.log" | head -2
```

先预测第一笔响应会在哪个 tick 返回，再查日志。当前配置每 tick 为 1 ps，第一笔请求仍在 50,000 tick 发出。延迟由 10 ns 改为 20 ns 后，第一笔响应从 60,000 推迟到 70,000 tick。

分两条路径读，最后在 gem5 的事件队列汇合。

- **桥的回调**：[nb_transport_bw](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L560) 把 `pec` 排到 `curTick() + delay.value()`。本实验的内存自身会调度响应，别把 10 ns 再加到桥上。
- **SC 调度**：[Kernel](../src/systemc/core/kernel.cc#L61) 交给调度器事件队列指针，[Scheduler](../src/systemc/core/scheduler.hh#L253) 管理定时通知和零延迟通知。两者最终依靠 [serviceOne](../src/sim/eventq.cc#L224) 更新当前 tick、执行事件。

**过关标准**：能说明为什么日志中同一个 tick 可以出现多次 `executed`，以及为什么先看到 END_REQ 仍需等待 BEGIN_RESP。需要复习时看 [时间同步原理图](tlm_time_sync.svg)。

## 5. 只改带宽，追踪一次重试

```bash
run_bridge_lab busy --bandwidth=1GiB/s
grep -E 'Received retry|getNextPacket' "$OUT/busy/trace.log" | tail -10
```

64 B 在 1 GiB/s 下占用传输通道约 59.6 ns，超过 50 ns 的发包间隔。内存开始拒收部分请求。按下面的顺序找出重试通知是怎样传回去的。

1. t2g 的 `sendTimingReq()` 失败，保存 `pendingPacket` 和 `pendingRequest`，暂缓 END_REQ。
2. 如果下一笔请求在此期间到达，g2t 的 `blockingRequest` 仍被占用，流量发生器必须保留新包。
3. 内存通知 [t2g::recvReqRetry](../src/systemc/tlm_bridge/tlm_to_gem5.cc#L559) 重发。成功后 t2g 发 END_REQ。
4. g2t 的 `pec()` 清空 `blockingRequest`，若之前拒收过新包，就调用 `sendRetryReq()`。流量发生器此时才记录 `Received retry`。

### 三次实验的本地实测结果

| 配置 | 生成包数 | 流量发生器收到的重试次数 | 已返回字节 | 平均读延迟（tick） |
|---|---:|---:|---:|---:|
| base，10 ns、8 GiB/s | 10 | 0 | 640 | 10,000 |
| slow，20 ns、8 GiB/s | 10 | 0 | 640 | 20,000 |
| busy，10 ns、1 GiB/s | 10 | 2 | 512 | 43,544 |

三组都在同一时间截止。busy 组有 8 笔读返回，不能据此判定丢了两个包。流量发生器的重试次数只统计它自己看到的重试，桥内部也可能独立重试。

**进阶自测**：如果请求顺利送出，但上游拒收响应，哪个变量会保留事务？从 [blockingResponse 的重试路径](../src/systemc/tlm_bridge/gem5_to_tlm.cc#L488) 反向阅读。这个分支没有通过上面的限带宽实验验证。

## 6. 从双桥实验过渡到自己的 NPU

![CPU 访问寄存器和 NPU 发起 DMA](tlm_bridge.png)

前五关使用已有模型。下面三个练习需要自己实现 SC 模块，建议每次只替换一端。双桥实验只验证传输、调度和请求背压，没有验证设备寄存器语义或写回数据的正确性。

| 练习 | 保留与替换 | 验收方法 |
|---|---|---|
| A. SC RAM | 保留 gen 和 g2t，用 SC Target 替换 t2g 和内存。参考 [目标模型](../util/systemc/systemc_within_gem5/systemc_gem5_tlm/sc_tlm_target.cc) 和 [接线示例](../util/systemc/systemc_within_gem5/systemc_gem5_tlm/config.py) | 为 RAM 加实际存储，使用能校验数据的发起方，向同一地址写入再读回，比较每个字节 |
| B. SC DMA | 保留 t2g 和内存，用 SC Initiator 替换 gen 和 g2t | 给非阻塞 payload 配置内存管理器和有效缓冲区，先写后读 64 B，检查响应状态和数据 |
| C. NPU 联调 | 按总览图把两座桥分别接到寄存器口和 DMA 口，经 XBar 接入系统。参考 [ARM 双向接线](../configs/example/arm/devices.py#L285) | CPU 配置地址和长度并启动，NPU 搬运数据后置完成位，CPU 轮询并核对目标缓冲区 |

最后试着脱离文档画出两张图：一张只画请求、响应和端口，另一张只画事件和时间。能在两张图上指出同一笔读在哪一刻被接受、在哪里等待、何时返回，就可以开始定位自己模型里的时序问题了。
