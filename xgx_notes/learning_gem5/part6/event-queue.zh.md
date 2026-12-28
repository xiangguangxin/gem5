# gem5 事件队列：从排期到执行

在 gem5 中，组件决定**何时做**，通过 `schedule()` 提交事件；事件队列决定**下一个轮到谁**；事件的 `process()` 定义**具体做什么**。下面用同一组事件说明这个过程。

## 1. 排期：组件怎样安排一个事件？

假设组件想让事件 A 在 Tick 100 执行。它调用 `schedule(A, 100)`，队列记录 A 的执行时间，并设置 A 的 `Scheduled` 标志。

这三个名称分别对应一个操作、一项状态和一个查询：

| 名称 | 在例子中的含义 |
| --- | --- |
| `schedule(A, 100)` | 把 A 安排在 Tick 100。 |
| `Scheduled` | A 身上的标志，表示它已有一次排期，正在等待处理。 |
| `A.scheduled()` | 读取该标志。排期后返回 `true`，等队列取出 A 时变为 `false`。 |

## 2. 排序：下一个轮到谁？

假设队列里有 A、B、C、D 四个事件。括号中依次为 **(Tick, 优先级)**。Tick 和优先级都相同的事件属于同一组，源码称为 *bin*。

```text
head ──► A (100, 0) ──nextBin──► C (100, 50) ──nextBin──► D (160, 0)
         │
         │ nextInBin
         ▼
         B (100, 0)
```

读这张图时，依次看三个条件：

1. **先看 Tick。** Tick 越小越先处理，所以 A、B、C 都排在 D 前面。
2. **同 Tick 看优先级。** 数值越小越先处理，所以 A、B 所在的组排在 C 前面。横向的 `nextBin` 指向下一组的组首。
3. **同 Tick、同优先级看入组顺序。** 新事件插在组首，纵向的 `nextInBin` 指向同组的下一个事件。图中是 B 先入、A 后入，所以先取 A、再取 B。如果 A 先入、B 后入，就先取 B、再取 A。

因此，假设处理期间没有事件改变排队情况，图中的取出顺序是 **A → B → C → D**。

## 3. 执行：从队首到回调

仿真循环每调用一次 `EventQueue::serviceOne()`，队列就处理一个队首事件。以图中第一次调用为例，假设 A 有效：

1. **取出 A。** `serviceOne()` 清除 A 的 `Scheduled` 标志。B 接替 A 成为 `head`，并继承 A 指向 C 的 `nextBin`。
2. **更新模拟时间。** 队列将当前 Tick 设为 A 的执行时间 100。
3. **执行 A 的工作。** `serviceOne()` 调用 `A.process()`。自定义事件可以直接在 `process()` 中实现处理逻辑；对于 `EventFunctionWrapper`，`process()` 会调用创建事件时绑定的回调函数。

这里有两个容易忽略的细节：

- **一个事件对应一次处理，同一个 Tick 可以处理多个事件。** 在图中，若四个事件都有效，连续四次调用所执行的回调分别看到 Tick 100、100、100、160。
- **回调开始时，本次排期已经清除。** 如果 A 需要周期性执行，它可以在自己的回调中再次调用 `schedule(A, 120)`。这会创建一次新排期，使 `A.scheduled()` 再次为 `true`。

## 4. 取消：如果 A 已经排期，但无需执行呢？

回到 A 已入队、尚未被取出的时刻。组件可以标记这次事件作废，也可以立即撤销排期。

| 组件的操作 | 调用后 A 的状态 | 随后会发生什么 |
| --- | --- | --- |
| `A.squash()` | A 仍在队列中，`scheduled()` 为 `true`，同时带有 `Squashed` 标志。 | 轮到 A 时，`serviceOne()` 将其取出并清除两个标志，跳过时间更新和 `A.process()`。 |
| `deschedule(A)` | A 立即移出队列，`scheduled()` 变为 `false`。 | 本次排期已撤销，仿真循环无需再取出这一次的 A。 |

## 补充：并行仿真中的入队路径

在并行模式下，如果调度目标是其他事件队列，或者调度时设置了 `global` 参数，事件会先进入目标队列的 `async_queue`。目标队列通过 `handleAsyncInsertions()` 将暂存事件插入有序链表，再按第 2 节的规则取出。

## 源码入口

- [schedule()：记录排期并选择入队路径](../../../src/sim/eventq.hh#L758)
- [insertBefore()：链接事件组与组内成员](../../../src/sim/eventq.cc#L90)
- [doSimLoop()：驱动事件处理的仿真循环](../../../src/sim/simulate.cc#L293)
- [serviceOne()：更新队首、检查作废标志并执行事件](../../../src/sim/eventq.cc#L224)
- [EventFunctionWrapper::process()：调用绑定的回调](../../../src/sim/eventq.hh#L1162)
- [handleAsyncInsertions()：合并异步事件](../../../src/sim/eventq.cc#L458)
