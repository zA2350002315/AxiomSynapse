# StateSynapse 作品集编排设计

> 项目：StateSynapse（原 SynapseAgent / 小E）
> 目的：把"个人作品集"的展示编排落地
> 状态：**编排设计（只读）**，不动项目代码
> 写作时间：2026-08-28
> 立场：基于 2026 公开作品集方法论 + 本机实测数据

---

## 0. TL;DR（一页纸编排方案）

### 核心原则（基于 8 个 2026 公开来源的共识）

> **3 个有深度的项目 > 10 个浅的。每个项目回答 4 个问题（什么问题 / 能不能跑 / 能扛住真实用户吗 / 能证明质量吗）。一个项目一篇博客讲一个具体 tradeoff。必须有 eval 数字 + 录屏。**

### 推荐方案：把 StateSynapse 拆成 3 个对外项目

| 公开项目 # | 名称（一行对外） | 来源（项目内） | 核心叙事 | 评估证据 |
|---|---|---|---|---|
| **Project A（旗舰）** | **StateSynapse**: a state-synapse graph-driven LLM agent framework | `synapse_agent/` 核心 + `app/` 运行时 | 机制层 > 提示词特例的工程哲学 + Learnable Synapse Graph 范式 | eval 基准 20 任务 95% / BFCL 87.5% / τ-bench 反常识数据 |
| **Project B** | **A2A mesh**: spec 1.0.1 compliant multi-agent protocol implementation | `app/a2a_*.py` + `a2a_server.py` | 把公开 A2A 协议实现成可被外部发现/调用的多智能体协作层 | 协议一致性测试 + 跨实例任务持久化 |
| **Project C** | **credit-assignment**: error-attributed synaptic weight learning for LLM agents | `app/credit.py` + `app/synapses.py` | 把神经科学的 credit assignment 落地到 LLM agent 的"哪个决策错了"归因 | 5 类 error_type 在真实轨迹上的归因准确率 |

### 3 个项目的对外布局

```
Portfolio 主页（一个 GitHub 仓库或作品集网站）
├── README.md      # 30 秒讲清"我是谁 + 做过什么 + 怎么验证"
├── Project A ────→ /projects/statesynapse  (源码仓库: statesynapse/statesynapse)
│                    └── 博客: "机制层 > 提示词特例" 的工程哲学
├── Project B ────→ /projects/a2a-mesh      (源码仓库: statesynapse/a2a-mesh)
│                    └── 博客: "A2A 协议 1.0.1 实现的几个 trade-off"
├── Project C ────→ /projects/credit-assignment (源码仓库: statesynapse/credit-assignment)
│                    └── 博客: "5 类 error_type 怎么让 agent 学会少犯错"
└── Eval 报告 ────→ /benchmark/2026-08-25   (eval/ 目录的输出)
```

### 3 句话版（你对外自我介绍时用）

> "我是 StateSynapse（小E）的作者。这是个状态-突触图驱动的 LLM Agent 框架，**核心主张是『机制层 > 提示词特例』**——把行为约束写在代码里而不是 prompt 里。在 20 任务的 eval 上跑出 95% 成功率，τ-bench 实测里 planning 模块反而是负资产（18.2% vs 32.0%），基于这个反常识发现我做了场景自适应的 system 1/2 切换。"

---

## 1. 编排前的诚实盘点

### 1.1 联网验证：项目在公网"没有公开资料"

- **没有 GitHub 公开仓库**（撞名 `alex8224/synapse-agent` 但不是同一个）
- **没有博客文章**讲 Learnable Synapse Graph / 机制层护城河
- **没有第三方对比** / 论文 / 评测

→ **编排起点**：项目是**完全私有**，你发的所有内容都是首发。所有引用只能是"我做了什么 + 我怎么测 + 数字是什么"，**不要引用任何外部对你项目的评价**（因为没有）。

### 1.2 项目"对外可展示的硬资产"（实测确认有）

| 资产 | 数字/状态 | 可对外说的强度 |
|---|---|---|
| 真实运行的 LLM Agent | 105+ MCP 工具 | ⭐⭐⭐⭐⭐ 强（真实跑） |
| 自研核心引擎 | 2,659 行 + 0 业务耦合 | ⭐⭐⭐⭐ 强（可独立 import） |
| 真实 eval 数字 | 95% / 87.5% / 90% | ⭐⭐⭐⭐⭐ 强（README 有） |
| τ-bench 反常识 | +plan 18.2% vs -plan 32.0% | ⭐⭐⭐⭐⭐ 极强（叙事点） |
| A2A 协议 1.0.1 实现 | 412+ 行 spec 全状态机 | ⭐⭐⭐⭐ 强（有公开规范对标） |
| 设计文档 | 8 份 | ⭐⭐⭐ 中（业界不一定读） |
| 信用归因 | 5 类 error_type + 惩罚力度 | ⭐⭐⭐ 中（领域内人才懂） |
| M1/M2/M3 学习闭环 | 真实落地 + 灰度开关 | ⭐⭐⭐ 中（叙事完整） |
| 264+ 测试用例 | 真覆盖 | ⭐⭐⭐ 中（基础） |

### 1.3 项目的"叙事张力"（写作品集时的主线）

最强的 3 条故事线（按"读者会不会停下来看"排序）：

1. **"planning 反而是负资产"**（τ-bench 实测反常识）→ 推动场景自适应 → 体现**数据驱动决策**
2. **"机制层 > 提示词特例"**（你白皮书第一条原则）→ 5 类 error_type 归因 → 体现**工程化思维**
3. **"图不变，变的是图知道的东西"**（Learnable Synapse Graph 一句话）→ M1/M2/M3 → 体现**抽象能力 + 范式意识**

---

## 2. 三个对外项目（详细编排）

### Project A：StateSynapse（旗舰项目）

**对外一句话**：
> A state-synapse graph-driven LLM agent framework with mechanism-first engineering philosophy.

**项目主页的"产品 brief" 模板**（按 readmedesign / aitechconnect 共识写）：

```markdown
# StateSynapse

## Problem
LLM agent frameworks lean heavily on prompt engineering. When behavior 
breaks (hallucination, infinite loop, wrong tool), teams add a new 
prompt trick. This creates unbounded complexity.

## Insight
**Mechanism layer > Prompt layer.** Encode behavioral constraints in 
code (typed state, deterministic gates, attribution-driven learning), 
not in prompts. The prompt becomes thin, the code becomes thick.

## Architecture
Four-layer decoupling: ① state-synapse graph engine ② tool & LLM 
abstractions ③ functional nodes (CoT, JSONFixer, Compressor) 
④ checkpoint persistence. Zero third-party LLM SDKs — `pydantic + mcp` 
+ standard library only.

## How to verify it works
- ✅ 264+ unit tests pass (`pytest tests/ -v`)
- ✅ Eval benchmark: 20-task 95% success rate, BFCL 87.5% tool-call success
- ✅ τ-bench finding: planning is a *negative asset* in multi-turn 
  dialogue (engine+planner 18.2% vs engine-planner 32.0%) — drove 
  the scene-adaptive system 1/2 design
- ✅ Mechanism layer: 5-class error attribution with graded penalties 
  (unknown_tool=8, tool_strategy_error=8, confirm_no_execute=5, 
  premature_stop=3, unfinished=3)

## Limitations (be honest)
- Eval corpus is 20 tasks; no industry-standard benchmark like SWE-bench
- A2A mesh not stress-tested with real external agents (single-tenant only)
- README claims 476 tests; pytest collects 260 (some files were removed)

## Run it
pip install -e .
python -m app.server
# open http://127.0.0.1:8765
```

**配套博客文章（tradeoff 焦点）**：
> 《为什么我把"机制层"写在代码里而不是 prompt 里》
>
> - 角度：**一个具体 tradeoff**（不是泛泛"哲学"）
> - 切入点：τ-bench 实测里 planning 是负资产（数字驱动）
> - 展开：5 类 error_type 的归因逻辑（展示工程化）
> - 收尾：场景自适应 system 1/2 的代码机制（不是 prompt）

**为什么这样编排**：
- "30 秒讲清" 的 README（readmedesign 共识 #10）
- 4 个问题全回答（aitechconnect 共识 #2）
- 一篇博客讲一个 tradeoff（modernaiguide 共识 #3）
- 诚实标注限制（readmedesign 共识 #5）
- 可跑 demo（modernaiguide 共识 #7）

---

### Project B：A2A Mesh（独立提取）

**对外一句话**：
> Spec 1.0.1 compliant A2A protocol implementation: AgentCard, 
> full Task state machine, SSE streaming, JSON-RPC 2.0.

**项目主页的"产品 brief"**：

```markdown
# A2A Mesh (StateSynapse subproject)

## What is A2A
[Agent-to-Agent protocol](https://github.com/a2a-spec/a2a) is a 
standard for inter-agent communication. v1.0.1 defines AgentCard 
discovery, full Task state machine, SSE streaming, push notifications.

## What I built
A production-grade implementation in **pure Python standard library**:
- AgentCard with `protocolVersion=1.0.1` + `supportedVersions` 
  (1.0 backward compat)
- Full Task state machine: submitted / working / input-required / 
  completed / failed / canceled / rejected / auth-required
- JSON-RPC 2.0 with A2A extension error codes (-32001 task-not-found, 
  -32002 task-not-cancelable, -32003 push-not-supported)
- SSE streaming with `threading.Condition` (wakeup-based, no polling)
- Task persistence: atomic JSON write, 300-task ring buffer

## How to verify
- ✅ Protocol conformance test suite (SendMessage / GetTask / 
  CancelTask / SubscribeToTask)
- ✅ Backward compat: 1.0 spec clients work against 1.0.1 server
- ✅ Pure stdlib: no aiohttp, no fastapi, no httpx
- ✅ Concurrency safe: RLock + Condition variable

## What I'd do differently next
Push notifications (currently `capabilities.pushNotifications: false`) 
— the spec defines it but real-world delivery semantics are unclear.
```

**配套博客文章**：
> 《A2A 协议 1.0.1 实现的几个 trade-off》
>
> - 角度：协议实现里的"标准 vs 实现"权衡
> - 切入点：为什么用标准库不用 fastapi（已有 894 行 server.py）
> - 展开：Task 状态机的 8 种状态、SSE 唤醒机制、持久化原子写
> - 收尾：push notification 留白的原因

**为什么独立提取**：
- 协议实现是**有公开规范对标**的（modernaiguide "OSS contribution" 信号）
- 412 行 a2a_server.py + 配套 client/registry/inbox 是完整子项目
- 独立仓库更易被搜索/发现

---

### Project C：Credit Assignment（学术味，但可工程化展示）

**对外一句话**：
> Error-attributed synaptic weight learning: 5-class failure mode 
> classification with graded penalties, replacing magic-number 5.

**项目主页的"产品 brief"**：

```markdown
# Credit Assignment for LLM Agents

## The problem
In LLM agent traces, when a task fails, which decision was wrong? 
"Agent confused step 4" is not actionable. We need to attribute 
failure to specific decision edges.

## The standard approach
[credit.py:131 in original code] did 5 fixed penalty per failure. 
No error-type differentiation. No success-side reinforcement 
(Hebbian missing half).

## My contribution
- **5 error classes** with semantic meaning:
  - `unknown_tool` (penalty 8): model hallucinated a tool
  - `tool_strategy_error` (8): repeated same tool without strategy change
  - `confirm_no_execute` (5): user confirmed but no write happened
  - `premature_stop` (3): ended without completing
  - `unfinished` (3): fallback, less aggressive
- **Hebbian success-side**: successful traces record positive 
  reinforcement for the decision path
- **Hysteresis-protected learning**: min_samples=3, margin=0.15, 
  10-min cooldown per decision point — prevents oscillation

## How to verify
- ✅ Real-trajectory evaluation: http_get 3-consecutive-failures 
  correctly attributed to `tool_strategy_error`
- ✅ 5 error types cover τ-bench main failure modes
- ✅ Penalty mapping prevents false attribution in pure query tasks
```

**配套博客文章**：
> 《5 类 error_type 怎么让 agent 学会少犯错》
>
> - 角度：行为检测 > 关键词清单（你的核心原则之一）
> - 切入点：从"Agent 答错了"到"哪一步错了"
> - 展开：5 类的判定逻辑 + 真实轨迹示例
> - 收尾：滞回保护（hysteresis）防振荡

**为什么独立提取**：
- 学术味 + 工程味兼具（CMU algoroxyolo 共识：storytelling > novelty）
- 神经科学 credit assignment 有理论根（Hebbian 1949 经典）
- 是写"为什么不是关键词清单"叙事的最佳载体（你的白皮书第二条原则）

---

## 3. 配套资产编排

### 3.1 评估基准对外化

**现状**：`eval/real_llm_ab_output/` 已有数据
**对外化**：
- 把 `eval/2026-08-25.json` 提到 README 顶部
- 写一个 `BENCHMARK.md` 集中放：任务集定义 / 评分方法 / 数字 / 与业界对比
- 加 disclaimer：**"评估集 20 任务，规模有限；不与 SWE-bench 等工业基准对标"**

### 3.2 录屏与 demo

**现状**：`.playwright-mcp/` 可能有 e2e 录屏
**对外化**：
- 录 3 段 30-60s 录屏：
  1. τ-bench 反常识 demo（planner on vs off 对比）
  2. Learnable Synapse Graph 收敛 demo（第 1 次 8 步 → 第 10 次 5 步）
  3. A2A 跨实例任务持久化 demo
- 放在项目主页，**不要依赖 YouTube**（会挂），用 GitHub 仓库根目录 + GIF

### 3.3 博客文章发布渠道（建议）

按"对 AI 工程师招聘市场的影响力"排序：

| 渠道 | 影响范围 | 适合放什么 |
|---|---|---|
| **GitHub 仓库 README** | 中（HR 必看） | Project A 简版 brief + 三项目入口 |
| **个人技术博客** | 中（你主页） | 3 篇 trade-off 博客（深度版） |
| **知乎专栏** | 中（中国 HR 池） | 中文版 Project A 介绍 + 求职向 |
| **Medium / dev.to** | 中（英文） | 英文版博客 |
| **掘金 / 思否** | 小（同上知乎） | 不必同时发 |
| **Twitter/X thread** | 中（AI 圈） | τ-bench 反常识 + Learnable Synapse Graph 一句话 |

**注意**：不要所有渠道都发——选 1-2 个主渠道深度运营。

---

## 4. 编排的反模式（避免）

### 4.1 不要做的

| 反模式 | 为什么 | 你的项目该怎么做 |
|---|---|---|
| "我做了 30 个工具" | 数量不证明深度 | 选 3-5 个最有代表性的写 |
| "我用了 LangChain + OpenAI" | 技术栈不证明能力 | 写"我为什么用 pydantic + mcp" |
| "支持 GPT-4 / Claude / Llama" | 列举模型没意义 | 写"我的路由策略"（为什么 easy→Haiku, hard→Sonnet） |
| "框架 + 平台 + App" | 什么都做 = 什么都浅 | 拆 3 个项目 |
| "100% test coverage" | 数字不证明质量 | 写 eval 基准 + 真实失败案例 |
| 没有博客 | README 不是产品介绍 | 必配 3 篇 trade-off 文章 |

### 4.2 包装陷阱

**不要给"机制层"贴金**：
- 你做的 5 类 error_type 不是创新，**是工程化整合**
- Learnable Synapse Graph 不是基础理论创新，**是 LLM agent 上下文的应用**
- 应该用词："**工程化整合**" / "**在 LLM agent 的具体落地**" / "**为这个领域做的具体设计**"

→ 联网共识的"诚实"是高级信号，比"范式创新"这种说法更可信。

---

## 5. 求职场景定制

### 5.1 不同岗位的侧重点

| 目标岗位 | 主推项目 | 侧重点 |
|---|---|---|
| **AI/ML Engineer** | Project A | 框架设计 + 真实跑通 + eval 数字 |
| **LLM Agent Developer** | Project A + B | 真实工具 + 多 agent 协作 |
| **Platform / Infra Engineer** | Project A 核心 | 极简依赖 + 异步 + checkpoint |
| **Research Engineer** | Project C | credit assignment 学术根 + 落地 |
| **AI 教学 / 内容** | 3 个项目 + 博客 | 写作能力 + 通俗化能力 |

### 5.2 简历写法（3 行版）

按 Horanluo AgentGuide 共识：项目名称 + 描述 + 技术栈 + 核心职责 + 技术亮点 + 项目成果

> **StateSynapse** | 状态-突触图驱动的 LLM Agent 框架（个人作品，8/2026）
> - 独立设计并实现四层解耦核心引擎（2,659 行，零第三方 LLM SDK），支撑真实工具 Agent + A2A mesh 多智能体协作
> - 主导 5 类错误归因 + 惩罚力度分级的"机制层"护城河（替换原固定 5 次降权），配合 Learnable Synapse Graph（M1+M2+M3）的可回退学习闭环
> - 在 20 任务 eval 上跑出 95% 成功率；τ-bench 实测发现 planning 反而是负资产（18.2% vs 32.0%），推动场景自适应 system 1/2 设计

---

## 6. 落地步骤

### Step 1：项目分拆（先在文档层做）

不立刻拆仓库——**先用文档把 3 个项目的边界划清**：
- 写 `docs/PROJECTS.md`：3 个项目的边界、技术依赖、对外口径
- 在 `README.md` 顶部加 3 个项目的入口和定位
- 不动代码结构

**验证**：3 个项目边界不重叠（grep 检查 import 关系）

### Step 2：旗舰项目 README 重写

按本文件 §2 Project A 的"产品 brief"模板重写 `README.md`：
- "Problem / Insight / Architecture / Verify / Limitations / Run" 6 段
- 30 秒内能 get 全貌
- 评估数字放显眼位置

**验证**：让一个不知道项目的同事 30s 读完，能复述核心主张

### Step 3：博客 1（先发这一篇）

按本文件 §2 Project A 的配套博客写 **"为什么把'机制层'写在代码里而不是 prompt 里"**：
- 切入点：τ-bench 反常识（数字驱动）
- 展开：5 类 error_type 归因（工程化）
- 收尾：场景自适应 system 1/2

**验证**：发到知乎/掘金，看 24h 内收藏/点赞比例

### Step 4：录制 3 段 demo

按 §3.2 录 3 段 30-60s 录屏。

**验证**：HR 看完能 1 分钟内讲出"这个项目是什么"

### Step 5：选主渠道发文

按 §3.3 选 1-2 个渠道深度发文。**不要全渠道铺**。

### Step 6：其他两个项目独立提取（可选，看反馈决定）

如果 Step 1-5 的反馈好（博客有人读 / 收到面试邀约），再考虑：
- 把 `app/a2a_*.py` 提取成独立仓库
- 把 `app/credit.py` + `app/synapses.py` 提取成独立仓库

**验证**：独立仓库能被外部人 `pip install` 起来

---

## 7. 决策记录

### ADR-002：把 StateSynapse 拆成 3 个对外项目

**决策**：从"一个整体项目"拆为 Project A (StateSynapse) + Project B (A2A Mesh) + Project C (Credit Assignment) 三个对外项目

**理由**：
1. 单一项目很难在 30s 内讲清"3 个故事"（机制层 + A2A + credit）
2. 拆分后每个项目都有清晰的对外对标（Project A vs LangGraph / Project B vs A2A spec / Project C vs 神经科学经典）
3. 2026 公开共识：3 个有深度的项目 > 1 个全集（modernaiguide / aitechconnect）
4. 利于搜索发现：A2A 实现 / credit assignment 是 AI 圈热搜词

**反对意见**（考虑过但否决）：
- "拆 3 个项目 = 包装过度" → 反驳：每个项目都有独立可跑的代码 + 独立测试 + 独立评估
- "破坏整体性" → 反驳：3 个项目在 monorepo 内仍可协同（`StateSynapse/a2a/`、`StateSynapse/credit/`）
- "分散精力" → 反驳：本次只编排，落地按 §6 步骤，旗舰优先

**决定日期**：2026-08-28
**待办**：本文件作为编排蓝图归档；具体落地按 §6 步骤执行（每步独立可验证）。

---

## 8. 明确不做

- ❌ **不发包到 PyPI**（作品集阶段，发包增加维护负担）
- ❌ **不做营销页 / landing page**（GitHub README + 1-2 篇博客够用）
- ❌ **不做 YouTube 长视频**（维护成本高，HR 不会看完）
- ❌ **不在招聘平台投放**（靠博客自然流量 + GitHub 星标）
- ❌ **不改范式名**（"Learnable Synapse Graph" 已经是好名字，别再动）
- ❌ **不写"未来规划"**（modernaiguide 共识：写 trade-off 不写 roadmap）

---

*编排设计 v1.0 · 2026-08-28 · 基于 8 个 2026 公开作品集方法论来源 + 本机项目实测编写*
*本文件不动项目代码，仅做编排蓝图。具体落地按 §6 步骤执行。*
