# 08 · 构建 MSI 并运行测试

[系统架构](02_ruby_architecture.md) · [上一章 · 目录控制器](07_directory_controller.md) · [事务时序速查](01_msi.md#transactions)

从仓库根目录执行命令。先用 RubyTester 检查数据，再按地址核对状态转换，最后用双核程序观察共享访问。每次运行使用独立的输出目录。

## 先明确每种测试能回答什么

| 想验证的问题 | 选择的实验 | 应保留的证据 |
|---|---|---|
| 读回的字节与预期一致吗？ | RubyTester | 完成原因、检查次数和错误信息 |
| 一次写升级先收到数据还是确认？ | [第 09 章的 upgrade](09_protocol_trace.md) | 同一块地址的两端 L1 与目录日志 |
| 双核程序能否在该配置下跑完？ | threads | 工作负载输出、退出原因与统计 |

随机测试通过只覆盖本次实际执行的访问。定向流量的 `Completed time slots` 只说明仿真到达预定时刻，还要核对每个源的完成数量和 `Seq Done`。两种检查配合，才能区分数据错误、请求未完成和单纯的时序差异。

## 1. 确认构建包含教学 MSI

[协议配置](../../../src/learning_gem5/part3/Kconfig)决定是否生成 MSI 控制器。已有 X86 构建时先检查实际配置。

```bash
rg -n 'RUBY|PROTOCOL|USE_X86_ISA' build/X86/gem5.build/config
```

若未启用 `RUBY_PROTOCOL_MSI=y`，创建独立的 X86_MSI 构建选项。已有同名文件时，以下脚本会打印其内容，核对 Ruby、MSI 和 X86 三项设置后继续。

```bash
if [ -f build_opts/X86_MSI ]; then
    cat build_opts/X86_MSI
else
    cat > build_opts/X86_MSI <<'CONFIG'
RUBY=y
PROTOCOL="MSI"
RUBY_PROTOCOL_MSI=y
BUILD_ISA=y
USE_X86_ISA=y
CONFIG
fi
```

```bash
scons build/X86_MSI/gem5.opt -j2
```

```bash
rg -n 'RUBY_PROTOCOL_MSI|PROTOCOL|USE_X86_ISA' build/X86_MSI/gem5.build/config
```

下文使用 `build/X86_MSI/gem5.opt`。若复用其他已启用 MSI 的构建，请相应调整路径。

## 2. 运行 100 次随机检查

[ruby_test.py](../../../configs/learning_gem5/part3/ruby_test.py) 配置两个模拟请求源、1 GHz 时钟和 50 ns 的 SimpleMemory。[test_caches.py](../../../configs/learning_gem5/part3/test_caches.py) 将测试器连接到 Sequencer。

```bash
build/X86_MSI/gem5.opt \
  --outdir=m5out/learning/r5_random \
  configs/learning_gem5/part3/ruby_test.py
```

检查退出原因是否为 `Ruby Tester completed`。这是 [RubyTester](../../../src/cpu/testers/rubytest/RubyTester.cc) 达到检查目标时发出的退出原因。一次检查可能包含多次访存。

## 3. 采集 ProtocolTrace

```bash
build/X86_MSI/gem5.opt \
  --outdir=m5out/learning/r5_trace \
  --debug-flags=ProtocolTrace \
  --debug-file=protocol.log \
  configs/learning_gem5/part3/ruby_test.py

rg -n 'Load|Store|GetS|GetM|Data|InvAck|MemData' \
  m5out/learning/r5_trace/protocol.log
```

按地址筛选日志并对照[四组实验](09_protocol_trace.md)。若日志缺失，先核对输出目录和调试标志。

```bash
build/X86_MSI/gem5.opt --debug-help
```

## 4. 运行双核 threads 程序

[simple_ruby.py](../../../configs/learning_gem5/part3/simple_ruby.py) 用两个 X86TimingSimpleCPU 运行同一多线程程序，内存改用 MemCtrl 和 DDR3。[msi_caches.py](../../../configs/learning_gem5/part3/msi_caches.py) 为每核建立一个 Sequencer 和统一 L1。三个控制器各接一个 Switch，交换节点之间通过有向链路全互连。

```bash
readelf -l tests/test-progs/threads/bin/x86/linux/threads | rg interpreter
```

仓库的 threads 二进制需要 x86-64 动态加载器和共享库。在 ARM 主机上若缺少 `/lib64/ld-linux-x86-64.so.2`，程序会在加载阶段退出。可以直接运行[定向实验](09_protocol_trace.md)，这四组访问由 PyTrafficGen 发出。

```bash
build/X86_MSI/gem5.opt \
  --outdir=m5out/learning/r5_threads \
  configs/learning_gem5/part3/simple_ruby.py
```

先检查退出原因和程序输出，再核对配置与统计。

```bash
rg -n 'MSI|Ruby|SimpleNetwork|cacheMemory|assoc|size|virtual_network' \
  m5out/learning/r5_threads/config.ini
rg -n 'hit|miss|latency' m5out/learning/r5_threads/stats.txt
```

`config.ini` 和 `config.json` 记录实际实例及参数，`stats.txt` 汇总计数和延迟。要观察伪共享，可在脚本路径之前加入第 3 步的两个调试参数，查找同一行反复转移写权限的记录。判断伪共享还需确认线程访问的是行内不同变量。

## 扩展实验 · 扩大检查规模

复制脚本到原目录，沿用相同的模块搜索路径。

```bash
cp -n configs/learning_gem5/part3/ruby_test.py \
  configs/learning_gem5/part3/ruby_test_lab.py
```

只把副本中的 `checks_to_complete=100` 改为 `1000`，再执行下列命令。

```bash
build/X86_MSI/gem5.opt \
  --outdir=m5out/learning/r5_random1000 \
  configs/learning_gem5/part3/ruby_test_lab.py
```

记录退出原因和随机种子。若出现数据错误或死锁，用相同种子采集日志，按出错地址查最后一次成功的转换，再检查[输入队列与资源](05_message_buffer.md)。比较不同运行的时间时先核对 tick 单位，`ruby_test.py` 显式设置每 tick 为 1 ns。

## 常见问题

| 现象 | 先检查什么 |
|---|---|
| 缺少 MSI 控制器类型 | 实际 build 是否启用 RUBY_PROTOCOL_MSI，而非先修改状态机 |
| 找不到 msi_caches/test_caches 模块 | 配置副本是否放在原配置同目录 |
| 找不到 threads 程序 | 工作负载路径与二进制是否存在 |
| 找不到 libpython 动态库 | 启动环境中的动态库搜索路径 |
| 测试没有正常完成 | 退出原因、数据检查错误、panic、死锁检测信息 |
| trace 文件找不到 | outdir、debug-file 参数及 debug flag 是否正确 |
| tick 数字看起来差了 1000 倍 | 全局 tick 单位是否不同 |

下一章用[四组定向访问](09_protocol_trace.md)复现冷读、共享读、写升级和所有权转移。
