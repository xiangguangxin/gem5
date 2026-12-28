# 09 · 用 ProtocolTrace 验证四种 MSI 事务

[目录](README.md) · [上一章 · 构建与运行](08_config_and_run.md) · [时序图](01_msi.md#transactions)

随机测试能发现数据错误，但很难指定下一条请求。这里用两个 PyTrafficGen 直接连接两个 Sequencer。A 对应 L1 0，B 对应 L1 1。每组实验重启仿真，让地址 `0x1200` 从两个 L1 均为 I 的状态开始。

## 运行定向访问

[实验脚本](msi_trace.py) 复用教学配置的 L1、目录和网络，用 1 GHz 时钟和 50 ns SimpleMemory。每个时隙长 500 ns，活动端只发送一笔 8 B 请求，另一端空闲。时隙之间按时间推进，检查日志时应确认前一笔已经完成。

```bash
for scenario in cold shared upgrade transfer; do
    out="m5out/learning/msi_$scenario"
    build/X86_MSI/gem5.opt --outdir="$out" \
        --debug-flags=ProtocolTrace --debug-file=protocol.log \
        xgx_notes/learning_gem5/part3_ruby_cache_coherence/msi_trace.py "$scenario" || break
    rg '0x1200' "$out/protocol.log"
    rg 'sources[01]\.(totalReads|totalWrites|totalReadLatency|totalWriteLatency)' "$out/stats.txt"
done
```

## 读懂一行日志

按 [StateMachine.py](../../../src/mem/slicc/symbols/StateMachine.py#L1750) 的输出顺序读取 tick、控制器编号、控制器类型、事件、旧状态与候选状态、块地址、备注。L1Cache 0 和 Directory 0 是不同的控制器，必须同时看编号和类型。

- `Resource Stall` 表示资源不足。先检查目标输出队列的容量。
- `Protocol Stall` 表示当前状态拒绝该事件。查该状态正在等哪个响应。
- 出现上述备注时，候选状态尚未提交。统计延迟时使用真正完成转换的记录。

## 实测结果

本次用 gem5 25.1.0.1 的 X86 通用目标文件与当前源码生成的 MSI 控制器重新链接，运行上述脚本。以下日志合并了多余空格，省略与前一组完全相同的起始读。时间单位为 1 ps，每个周期 1000 tick。

| 场景 | 访问顺序 | 最后一次访问的 Seq 延迟 | 请求源统计的末次访问延迟 |
|---|---|---|---|
| cold | A 读 | 63 周期 | 63001 tick |
| shared | A 读 → B 读 | 63 周期 | 63001 tick |
| upgrade | A 读 → B 读 → A 写 | 63 周期 | 63001 tick |
| transfer | A 写 → B 写 | 16 周期 | 16001 tick |

### 1. 冷读 · 谁承担了 63 个周期？

```text
1000 0 Seq Begin > [0x1200, line 0x1200] LD
2000 0 L1Cache Load I>IS_D [0x1200, line 0x1200]
7000 0 Directory GetS I>S_m [0x1200, line 0x1200]
59000 0 Directory MemData S_m>S [0x1200, line 0x1200]
64000 0 Seq Done > [0x1200, line 0x1200] 63 cycles
64000 0 L1Cache DataDirNoAcks IS_D>S [0x1200, line 0x1200]
```

从 `Seq Begin` 到 L1 处理 Load 用了 1 周期。请求到达目录用 5 周期，目录从 GetS 等到 MemData 用 52 周期，响应回到 L1 用 5 周期。合计 63 周期。52 周期包含目录与内存之间的排队和调度，不能直接把它当作 SimpleMemory 的延迟参数。

同一 tick 内，Seq Done 排在 L1 转换记录之前。原因是 `externalLoadHit` 在动作执行期间就调用 Sequencer，控制器在动作返回后才打印转换。[冷读动作](../../../src/learning_gem5/part3/MSI-cache.sm#L732) · [日志生成位置](../../../src/mem/slicc/symbols/StateMachine.py#L1750)

### 2. 共享读 · A 已有副本，B 从哪里取数据？

```text
501000 1 Seq Begin > [0x1200, line 0x1200] LD
502000 1 L1Cache Load I>IS_D [0x1200, line 0x1200]
507000 0 Directory GetS S>S_m [0x1200, line 0x1200]
559000 0 Directory MemData S_m>S [0x1200, line 0x1200]
564000 1 Seq Done > [0x1200, line 0x1200] 63 cycles
564000 1 L1Cache DataDirNoAcks IS_D>S [0x1200, line 0x1200]
```

B 的 Load 从 I 开始。目录从 S 进入 S_m，仍然等 MemData。A 没收到 FwdGetS。共享态下内存有最新值，因此第二次读与第一次读经历相同的延迟。[目录 GetS 转换](../../../src/learning_gem5/part3/MSI-dir.sm#L463)

### 3. 写升级 · 为什么没有经过 SM_A？

```text
1001000 0 Seq Begin > [0x1200, line 0x1200] ST
1002000 0 L1Cache Store S>SM_AD [0x1200, line 0x1200]
1007000 0 Directory GetM S>M_m [0x1200, line 0x1200]
1012000 1 L1Cache Inv S>I [0x1200, line 0x1200]
1017000 0 L1Cache InvAck SM_AD>SM_AD [0x1200, line 0x1200] Acks: -1
1059000 0 Directory MemData M_m>M [0x1200, line 0x1200]
1064000 0 Seq Done > [0x1200, line 0x1200] 63 cycles
1064000 0 L1Cache DataDirNoAcks SM_AD>M [0x1200, line 0x1200]
```

1. A 的 Store 触发 GetM。目录从共享集合中移除 A，只向 B 发 Inv。
2. B 在 1012000 失效，A 在 1017000 收到 InvAck。此时数据未到，`decrAcks` 把计数从 0 减到 −1。
3. 目录在 1059000 收到内存数据，返回的 Data 携带 1 个应收确认。A 算出 1 + (−1) = 0，直接从 SM_AD 进入 M。

目录和 L1 进入 M 相差 5 周期。这次确认在内存读期间就已返回，因此额外的失效消息没有延长关键路径。[响应解码](../../../src/learning_gem5/part3/MSI-cache.sm#L319) · [确认计数](06_cache_controller.md)

#### 用两条并行路径算出写升级延迟

以目录处理 GetM 的 1007000 tick 为分叉点。下列时间取自上面的日志，单位换算为本配置的周期。

| 路径 | 到达 A 的时间 | 从分叉点起耗时 |
|---|---:|---:|
| 目录发 Inv → B 失效 → A 收到 InvAck | 1017000 | 5 + 5 = 10 |
| 目录读内存 → 目录收到 MemData → A 收到 Data | 1064000 | 52 + 5 = 57 |

A 要等两条路径都完成。前 6 周期用于提交 Store 和传送 GetM，因此总延迟为 **6 + max(10, 57) = 63 周期**。把两条路径相加会重复计算并行等待的时间。

**推演题**：若只把确认路径延长到 70 周期，其他时序保持不变，结果会怎样？数据先到，A 从 SM_AD 转到 SM_A，再等 13 周期，由 LastInvAck 完成写。总延迟为 6 + 70 = 76 周期。这是按依赖关系计算的假设场景，未包含改变配置可能引起的额外竞争。

### 4. 所有权转移 · 为什么第二次写只用 16 周期？

```text
1000 0 Seq Begin > [0x1200, line 0x1200] ST
2000 0 L1Cache Store I>IM_AD [0x1200, line 0x1200]
7000 0 Directory GetM I>M_m [0x1200, line 0x1200]
59000 0 Directory MemData M_m>M [0x1200, line 0x1200]
64000 0 Seq Done > [0x1200, line 0x1200] 63 cycles
64000 0 L1Cache DataDirNoAcks IM_AD>M [0x1200, line 0x1200]
501000 1 Seq Begin > [0x1200, line 0x1200] ST
502000 1 L1Cache Store I>IM_AD [0x1200, line 0x1200]
507000 0 Directory GetM M>M [0x1200, line 0x1200]
512000 0 L1Cache FwdGetM M>I [0x1200, line 0x1200]
517000 1 Seq Done > [0x1200, line 0x1200] 16 cycles
517000 1 L1Cache DataOwner IM_AD>M [0x1200, line 0x1200]
```

A 先写未命中，向内存取回数据。B 再写时，目录保持 M，先把请求转给 A，再更新 Owner。A 响应 FwdGetM 并失效，B 收到 DataOwner。第二笔写耗时 1 + 5 + 5 + 5 = 16 周期，三段传输分别是 B 到目录、目录到 A、A 到 B。[旧持有者的动作](../../../src/learning_gem5/part3/MSI-cache.sm#L820)

## 如何核对统计值

每组检查 `totalReads` 与 `totalWrites` 之和，依次应为 1、2、3、2。对照每个源的每类操作，本例各自最多一次，因此对应的累计延迟就是该次延迟。增加请求数量后，需要按同一来源、同一操作类型计算平均值。

`Seq Done` 在 Sequencer 完成回调时打印。流量发生器在收到端口响应时停止计时。[PacketQueue](../../../src/mem/packet_queue.cc#L167) 将发包事件安排在最早下一 tick，因此实测请求源多出 1 tick。时隙中的空闲时间也计入总仿真时间，不能用仿真总时长除以访问次数估算单次访问延迟。

这些实验核对消息路径和完成次数。读回数据的正确性由[上一章的 RubyTester](08_config_and_run.md)检查。
