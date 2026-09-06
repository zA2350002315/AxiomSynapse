# 架构通读手册（所有权层）

> 目的：把 "AI 写的项目" 变成 "你拥有的项目"。
> 用法：先读本手册建立地图 → 对着源码过一遍每节的「追问防御」→ 答不上的回到对应小节。
> 覆盖范围：你要防守的～2000 行（core /program/ledger /memory_store），外加两个大文件的必答区域。
> 诚实声明：本手册由 AI 通读后撰写，你复核后它才真正属于你 ——
>
> **复核的过程本身就是所有权**
>
> 。

## 0. 全景 30 秒



```
用户消息 → server.py(/api/chat) → agent\_engine.ToolAgent.\_run\_impl

&#x20; → graph\_runtime.build\_graph 装配好的图（SynapseGraph.run）

&#x20;    ├─ llm\_node   ← 模型调用（tier 解析 → router → adapter → LiteLLM）

&#x20;    ├─ tool\_node  ← 工具执行（声明式：程序模式合成调用 / 模型驱动：默认 loop）

&#x20;    ├─ verify\_node ← 确定性校验门

&#x20;    └─ final\_node ← 收尾组装（质量门在此拦截）

&#x20; → 节点结束触发 hooks：ledger 记账 / tracer 轨迹 / transcript 存档 / checkpoint 落盘

&#x20; → route\_\* 决定下一节点，直到 final → 结果经 SSE 回前端
```

两条执行线：



* **loop 模式**（默认）：模型每轮决定下一步，全套上下文注入

* **程序模式**（编译范式）：工件 → 物化成图 → 确定性工具节点 + tier 槽位，**工具步零 LLM**



***

## 1. `synapse_agent/core.py`（465 行）— 图内核

**一句话**：一个与业务完全无关的异步状态机。全文件没有出现 "LLM"、"tool" 字样 —— 扩展能力全部由外层注入。

**结构地图**：



* L43-99 异常体系（7 个，分层是刻意设计，见下）

* L100-127 SynapseState（Pydantic）：thread\_id / step\_count / max\_steps / messages / scratchpad / next\_node / error / final\_output

* L139-451 SynapseGraph：注册 API + 主循环 + 内部实现

* L458+ 第 2 层注释头：工具与接口抽象层（文件在此结束，tools.py 接棒）

**五个关键决策与理由**：



1. **节点失败不抛出**—— 重试耗尽后错误写进 `state.error` 交路由处理（core.py:407-412），而不是向上炸。理由：错误是**数据**，路由可以据此改道（重规划 / 收尾），比异常中断优雅。

2. **两类错误例外**：`InterruptSignal` 穿透重试（HITL 挂起不能被吞，core.py:398-399）；`InvalidNodeResultError` 直接抛（契约违约是**编程错误**，重试和降级都是掩盖，core.py:400-401）。

3. **挂起 = 落盘 + 返回**：InterruptSignal 被主循环捕获后，把含恢复点的状态经 checkpoint\_saver 落盘并返回（core.py:292-303）—— 这就是 "跑三天的任务" 能跨进程恢复的机制本体。`resume()` 从 checkpoint 读回、写入 `human_decision`、从挂起节点重跑（core.py:337-371）。

4. **钩子异常隔离**：hooks 是可观测组件，异常记日志后继续（core.py:284-289）—— 观测故障绝不带崩业务。docstring 里写明了契约的另一面：钩子也不得承担 "必须成功" 的逻辑。

5. **每节点结束自动 checkpoint**：构造时传入 saver 即生效（core.py:311-313）—— 崩溃最多丢一步。

**追问防御**：



* *Q: 为什么自研 400 行内核而不用 LangGraph？* —— 要的不是功能，是**语义控制权**：挂起 / 恢复 / 错误路由 / 重试的每个语义都按本项目需要定义（如 NonRetryableError 不重试、钩子隔离），且省掉一个重框架依赖。400 行换完全掌控，划算。

* *Q: 并发安全吗？* —— 引擎运行时只读注册表、无 per-run 可变状态（core.py:142-144 注释），多实例可 asyncio.gather 并发；会话级状态在 SynapseState 里按 thread 隔离。



***

## 2. `app/program/schema.py`（284 行）— 工件格式 synapse.program/v1

**一句话**：把 "程序" 定义为可校验、可物化、可执行的数据 —— 图拓扑 + 预算 + tier + 验收契约 + 溯源。

**结构地图**：



* NodeSpec（kind: tool/llm/verify/hitl + tool/args/tier/prompt/on\_fail/condition）

* Budget（max\_tokens/max\_steps/deadline\_s）

* Acceptance（tests + pass\_n）/ Provenance（compiled\_by/trace\_ref/source\_task）

* ProgramMatch（keywords/regex/priority 路由命中规则）

* `to_graph_spec()`：工件 → 引擎 `_load_graph_spec` 同款拓扑 dict，节点 handler 由 kind 固定映射（tool→tool\_node 等），**零 handler 改动**

* `evaluate_condition()`：verify 节点的确定性契约求值器（contains/regex/json\_valid/schema/non\_empty）

**关键决策与理由**：



1. **节点 handler 复用引擎既有实现**—— 工件只描述 "什么"，执行语义继承引擎（审批 / 熔断 / 缓存全继承）。

2. `validate_topology()`**&#x20;在物化前拦截**：边引用存在性、tool 节点必有工具名。

3. **契约求值器是确定性代码，零 LLM**—— 验证门不依赖模型主观判断，这是 "信号源比自述严格" 的落点。

4. `from_graph_config()`：现有 graph\_config.json 可包成工件 —— 证明 "现有拓扑即已是程序"。

**追问防御**：



* *Q: 和 n8n/Dify 这类 workflow 引擎的区别？* —— 工件从**真实成功轨迹**蒸馏而来、带 pass^N 验收与账本摊销，且与 agent loop 共享同一引擎（可组合、可降级回 loop）。workflow 引擎没有 agent 语义，agent 框架没有验收门控的编译。



***

## 3. `app/program/runner.py`（\~210 行）— 执行器 + 验收门 + 登记处

**一句话**：工件喂给现有引擎的胶水，加上 "程序能否登记" 的确定性裁判。

**结构地图**：



* `ProgramRunner.materialize(agent)`：设 `agent.graph_spec = artifact.to_graph_spec()` → build\_graph——**尊重调用方显式 graph\_spec** 是 build\_graph 的关键前提

* `execute(agent, thread_id, message)`：物化 + agent.run

* `accept(thread_id?, timeout_s)`：跑 acceptance.tests（沙箱 run\_file /run\_command），**全过才 passed**

* `ProgramRegistry`：SQLite（synapse\_artifacts.db），status: candidate/active/deprecated

**关键决策与理由**：



1. **验收测试经沙箱执行**（run\_file AST 扫描 + run\_command 无 shell）—— 去掉了原型的 `subprocess(shell=True)` 任意命令执行面。

2. **相对路径相对仓库根解析**（`_REPO_ROOT`）—— 实测踩坑：调用方 cwd 可能是沙箱工作区。

3. `register(acceptance_passed=)` 记录验收结果 —— 登记处不只存状态，还存 "过没过门"。

**追问防御**：



* *Q: 验收测试谁写的？LLM 写的测试能信吗？* —— 手写工件的人写测试（fail-closed：无测试不登记）；LLM 编译的工件，测试作为工件的一部分随注册提交，且沙箱执行。信任来自 "测试是确定性的" 而非 "测试是谁写的"。

* *Q: pass^N 的 N 怎么执行？* —— accept () 单次判定全测试通过；连续 N 次由调用方循环施加（registry 记录每次结果）。



***

## 4. `app/ledger.py`（308 行）— 账本

**一句话**：把 GraphTracer 每节点的原始信号**持久化进 SQLite**，按机制归因 —— 摊销曲线的唯一数据源。

**结构地图**：



* `attach(app)`：on\_node\_start/on\_node\_end 钩子（与 GraphTracer 同范式，防重复挂载）

* `_on_end`：读 scratchpad 的 last\_usage /\_engine\_warns/tool\_call，每节点一行入 ledger\_events

* `exec_costs(program_id)`：按 thread 聚合每次运行总成本

* `amortize(pid, ...)`：program\_cumulative vs loop\_cumulative 两条曲线 + crossover\_run

* `record_compile / compile_cost`：物化墙钟（token 维度由调用方显式传）

**关键决策与理由**：



1. **fail-safe**：DB 异常吞掉打 warning，绝不冒泡进主流程 —— 观测层故障不致命。

2. `amortize`**&#x20;的诚实标注**：无真实 loop 基线时 `baseline_estimated=True` 并声明 "曲线不可信"——**宁可不出数，不出假数**。

3. **真分母来自&#x20;**`run_baseline`：把同任务默认 loop 的成本记到 `loop:<pid>` 标签，与程序运行严格分离。

**⚠️ 已知 bug（诚实标注，修法已定）**：`_on_end` 每节点读 `scratchpad["last_usage"]`——llm\_node 写入后**跨节点残留**，tool/final 节点的 node\_end 会把同一份 usage 重复入账 → per-thread 总和 **2 倍虚高**（实测 34.7k，实际 ≈17.4k）。**比例关系不受影响（两类执行同倍虚高），-70% 结论成立，但绝对值待修**。修法：llm 节点记账后 pop，或非 llm 节点跳过 usage 列。

**追问防御**：



* *Q: 成本怎么算的钱？* —— events 存 token；金额由前端 costStore 按模型价目换算（TracePanel 的今日已花）。



***

## 5. `app/memory_store.py`（776 行）— 四层记忆

**一句话**：SQLite 单表（facts）+ FTS5 + 语义双路检索 + 信任阶梯 + 关联图 + 衰减。

**结构地图**：



* `add()`：入库即分级 ——user 来源 active；**agent 来源 + 行为指令句式 → pending**（面板确认才生效）；与 active 高重合非重复 → **conflict**（挂起等拍板）；自叙事拒收（返回 -1）

* `top()`：注入级读取 —— 衰减排序 + 来源过滤 + **邻接扩展**（M3 双链）

* `search()`：FTS5 全文 + 语义向量双路 RRF 融合（embed\_fn 注入，不可用自动旁路）

* `feedback()`：used\_memories 反馈驱动 M1 衰减

* `capture_user_directive`（引擎级调用）：用户行为指令 / 偏好 → 原话即 evidence 直接入库（source=user）

* `effective_score`：`_decay` 的对外接口（memory\_tidy 消费）

**关键决策与理由**：



1. **信任阶梯**（本文件的安全核心）：`top()` 缺省**排除 agent 来源**——agent 自述未经人工确认不作为事实自动注入。生产注入（injection.py）显式传 `TRUSTED_SOURCES`。

2. **pending 而非直接拒**：agent 来源的行为指令有可能是对的 —— 挂起等人确认，既不中毒也不浪费。

3. **自叙事直接拒收**（返回 -1）：沙箱幻觉教训 ——agent 描述自身能力的陈述一律不收。

4. **偏好永不自动处理**：memory\_tidy 的陈旧撤回跳过 preference 类（用户偏好有最终决定权）。

**追问防御**：



* *Q: 和 Mem0/ReasoningBank 的区别？* —— 它们是策略项注入提示词；这里是**结构化事实库 + 信任阶梯 + 确定性整理工具**，信号源是确定性的（用户原话 / 引擎捕获），不是模型自述。

* *Q: 语义检索挂了怎么办？* —— 双路 RRF：语义路旁路后退化 FTS5 + token 重叠，永不硬失败。



***

## 6. 两个大文件的必答区域（不通读，能指认即可）

### `app/graph_runtime/ 包`（2050 行）



| 区域                     | 行号≈         | 你必须能说的                                                                        |
| ---------------------- | ----------- | ----------------------------------------------------------------------------- |
| `_wrap_program_node`   | 502-560     | 程序节点包裹：预算护栏 + `_node_cfg` 注入 + token 累加                                       |
| llm\_node 程序分支         | \~810-945   | 跳过目录注入（省 token）、lite 工具集、节点 prompt 注入、**tier 解析日志**                           |
| `route_llm` 审批分支       | 1274-1310   | FORCE\_APPROVE /strict/ 敏感写工具 → `_approval_target`（程序图缺 hitl 节点时 fail-closed） |
| `_answer_quality_gate` | \~1990-2070 | 收尾质量门：预算 0 = 只打标（SA\_QUALITY\_NUDGE\_LIMIT 可开）                                |
| tool\_node 程序分支        | \~1265      | **Gap 1 核心**：声明工具 / 参数合成调用，审批语义对齐默认 loop                                      |

### `app/agent_engine/ 包`（1500+ 行）



| 区域                 | 行号≈    | 你必须能说的                                         |
| ------------------ | ------ | ---------------------------------------------- |
| `register_program` | 1508   | 验收门通电：无测试 / 未过 → 仅登记不路由（fail-closed）           |
| `_route_program`   | 1549   | 显式 @program 直呼不受限；自动路由只在过验收池匹配                 |
| `_exec_program`    | \~1620 | 物化→运行→失败重编译循环（**manual 归属不自动重编译**）+ 预算注入 + 图还原 |
| `run_baseline`     | \~1755 | 同任务默认 loop，成本记 `loop:<pid>`—— 摊销真分母            |



***

## 7. 全局追问防御 Top 10



1. **为什么自研内核不用 LangGraph？** 400 行换挂起 / 恢复 / 错误路由 / 重试的完全语义控制 + 零重框架依赖；功能上 LangGraph 能做，但语义按本项目需要定义，且省掉版本漂移。

2. **AI 写的代码你怎么负责？** 主导架构与全部关键决策（有 ADR 与 commit 链），AI 编码，我做验收（589 测试 + 判决实验）。所有权 = 判断 + 通读 + 责任，本手册即通读记录。

3. **程序和 n8n/Dify workflow 的区别？** 工件从真实成功轨迹蒸馏、pass^N 验收、与 agent loop 共享引擎可降级 ——workflow 引擎没有 agent 语义，agent 框架没有验收门控编译。

4. **token 成本怎么保证？** 预算护栏（节点级拦截）+ 账本逐节点归因 + tier 分档 + 离线化上下文工程。判决实验实测 -70%。

5. **为什么验收门用确定性测试而不是 LLM 判定？** 信号源必须严格于被验证者 ——LLM 自判定与被砍的 "模型自述回流" 同风险（ReasoningBank 也承认 self-judged 是开放问题）。

6. **多会话并发隔离？** 引擎无 per-run 状态；会话状态在 SynapseState 按 thread 隔离；程序物化有实例级锁防 graph\_spec 交错。

7. **OpenRouter 401 的教训？** 线程 ID 复用 + restore\_session 复活旧 scratchpad → 模型解析漂移。修：实验线程唯一化；LLMError 带归因；待修：restore 时剥离 *program*\* 键。

8. **程序收益怎么量化？** ledger.amortize：程序累计 vs loop 真分母，交叉点判定；无基线时诚实标 baseline\_estimated。

9. **记忆的信任阶梯？** user 直入 /agent + 指令句式 pending /agent 自叙事拒收 / 注入只吃 user 来源（TRUSTED\_SOURCES）。

10. **之后的路线？** 调度器程序化（A）→ 蒸馏器（C，参考 AWM induction）→ 程序组合（B）→ tier 级联（D）。



***

## 8. 已知债务清单（诚实公示）



| 债务                                 | 影响                        | 修法                               |
| ---------------------------------- | ------------------------- | -------------------------------- |
| ledger 双记                          | per-thread 成本 2x 虚高（比例仍准） | llm 记账后 pop last\_usage          |
| 重编译绕过验收门                           | 新工件继承路由资格未复验              | recompile 后重跑 accept，未过 discard  |
| restore\_session 复活旧线程             | 线程名复用时状态污染                | 程序线程跳过 restore 或剥离 *program*\* 键 |
| evaluate\_condition "program" 永真占位 | 声明它等于无门                   | 实现或 schema 拒绝                    |
| add\_mcp\_adapter 握手无超时            | 异常环境挂死引擎会话                | 握手加超时                            |



***

*本手册对应 commit：7229bcb 之后的代码状态。源码变动后，先核对本手册再深读。*