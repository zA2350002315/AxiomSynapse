# 主流 Agent 框架对比（2026）—— SynapseAgent 对标分析

> 目的：在 SynapseAgent「继续开发」前，横向对标 2026 年主流 Agent 框架 / 平台，明确差异化与短板，给出开发优先级建议。
> 范围：国际 6 框架（LangGraph / AutoGen v0.4 / CrewAI / OpenAI Agents SDK / Pydantic AI / Smolagents）+ 国内 2 代表（Dify / Coze）+ 自研 SynapseAgent。
> 数据时点：2026-08，已联网核对各框架 2026 年版本动态。

---

## v2 更新（2026-08-19）：进度核对 + 差距刷新

> 初版（§0–§7）后，SynapseAgent 已完成一批 P0/P1 开发，且 2026 年 8 月框架格局又发生了重大变化（协议层定型）。本节重新对齐，并给出 v2 优先级。**注：用户已决定 A2A 生态联调先挂起（等同事侧就绪再续），A2A 规范补齐项因此放入挂起清单。**

### v2 结论先行

1. **P0 三件套已全部落地，生存级短板清零**：多模型适配器（OpenAI/Claude/GLM/Qwen + OpenRouter 通用通道，LLMRouter 多模型注册）✅、测试套件真正跑通 + CI（153 passed + GitHub Actions）✅、生产部署故事（Dockerfile / docker-compose / supervisord / DEPLOY.md）✅。
2. **最大格局变化：A2A 1.0 已定型为行业协议标准，而 SynapseAgent 提前踩中**。2026-04 A2A 1.0 稳定版发布：150+ 组织、三大云原生支持（Azure AI Foundry / Bedrock AgentCore / Vertex AI）、SDK 覆盖 Python/JS/Java/Go/.NET/Rust。行业选型已流行「三门槛」判断：**durable state + HITL 原语 / native MCP / native A2A**。SynapseAgent 三项**全部原生达成**（GraphTracer 持久化 + HumanApprovalNode / MCP 原生 / A2A 1.0 服务端+客户端+Bearer 加固）——这是对标 LangGraph、CrewAI（A2A 仅 growing / adapter 级）的**新护城河**。
3. **剩余差距从「生存问题」降级为「放大问题」**：其中**技能系统（Skills）是最大新缺口**（SKILL.md 已成跨厂商事实标准，SynapseAgent 缺「流程/知识封装」这层）；其余为生态/公开案例（纯时间问题）、A2A 1.0 规范补齐（Signed Agent Card 验签等，挂起中）、Trace 可视化、类型安全强化、eval 评估、前端框架化、多租户/多语言。
4. **竞品动态确认「窗口在收窄但方向已对齐」**：AutoGen 进入维护模式（MAF 1.0 合并后）、LangGraph 2026-08 新增 node caching / deferred fan-in / pre-post model hooks、ADK 2.0 四语言 1.0 + 原生 A2A、Pydantic AI 2.0 激进发版节奏成生产风险——SynapseAgent 的「极简 + 自愈 + 工程细节 + 双协议原生」组合仍成立。

### 初版 P0/P1/P2 → 落地进度核对

| 初版建议 | 状态 | 备注 |
| --- | --- | --- |
| P0-1 多模型适配器补全 | ✅ 已做 | `llm.py` OpenAICompatibleAdapter 基类 + OpenAI/Claude/GLM/Qwen 适配器 + `llm_registry.py` 共享注册 |
| P0-2 测试套件跑通 + CI | ✅ 已做 | 153 passed（含适配器/覆盖测试）+ `.github/workflows/ci.yml` |
| P0-3 生产部署故事 | ✅ 已做 | Dockerfile + docker-compose（restart 守护 + 健康探针）+ supervisord + DEPLOY.md |
| P1-4 类型安全强化 | △ 部分 | Pydantic State 已有；结构化输出校验 + RunContext 式依赖注入未做 |
| P1-5 可观测性可视化 | △ 部分 | GraphTracer + OTLP + 前端实时轨迹面板已通（/api/trace 跨会话持久化）；节点级耗时/token 图表未做 |
| P1-6 子 Agent 端到端 demo + eval | △ 部分 | researcher/coder/imagecreater + 模型分配 + 生图 MCP 链路已通；eval/ 评分未做 |
| P2-7 HTTP API 优先 / TS 端口 | △ 部分 | 自带 Web 控制台 + SSE 全 API；无 TS 端口 |
| P2-8 与 Equality-Agent 互通 | ✗ 未做 | 鉴权（pbkdf2+hmac）/多用户桶/长期记忆 RAG 可搬运 |
| P2-9 文档 | △ 部分 | DEPLOY.md 已有；架构图 / 迁移指南缺 |
| （新增）A2A 1.0 + 安全 | ✅ 已做 | 0.3.26→1.0 硬切、双实例真联调 3/3、Host 动态取、Bearer + Web/API 双面鉴权 |

### 2026-08 竞品动态刷新（本次联网核对）

- **AutoGen 进入维护模式**：MAF 1.0（2026-04-03 GA）合并 AutoGen + Semantic Kernel，原生 MCP + A2A，.NET + Python；2024 首选方案已成弃路，文档废墟仍在。
- **LangGraph 1.x**：仍是生产首选（Alice Labs 部署证据榜 9/10），2026-08 新增 node caching、deferred fan-in barriers、pre/post model hooks、content-block streaming；GitHub star 已反超 CrewAI；主力案例 Klarna/Uber/LinkedIn/BlackRock/JPMorgan。
- **Google ADK 2.0**：Python/Java/Go/TS 四语言全 1.0，原生 A2A，一条命令本地→生产（Vertex）；适合 Google Cloud / Java / Go 团队。
- **Claude Agent SDK**：生产 9/10，MCP 集成最深（200+ server 单行配置），computer use / extended thinking 原生。
- **OpenAI Agents SDK**：2026-04 更新加可配置 memory；OpenAI 模型优先，handoff 轻量路线。
- **CrewAI 1.14.7**：快速原型冠军，但 2026 实测 3-agent ticket triage 比 LangGraph 多用 ~18% token，复杂 handoff 抽象泄漏；A2A 支持仍为 growing 级。
- **Pydantic AI 2.0**：类型安全标杆，但 ~3 个月一 major 的激进发版是生产风险——对比 SynapseAgent 的稳定节奏反而是卖点。
- **AWS**：Bedrock Agents(Classic) 2026-07-30 停新客 → AgentCore（框架无关托管运行时，原生 MCP + A2A）。
- **协议层定型**：MCP（agent→工具）与 A2A（agent↔agent）双标准，Linux Foundation **Agentic AI Foundation（AAIF）** 共治；A2A 1.0 新增 **Signed Agent Card（JWS 验签）** 与多租户；MCP 2026-07-28 有 stateless 规格演进。

### v2 差距清单（按重要性）

0. ~~技能系统（Skills）~~ **✅ 已闭环（2026-08-20）**：L0/L1/L2 渐进加载 + 管理闭环（新建/编辑/删除 + read_skill_file 引用读取）+ 主/子 Agent 工具 + A2A 卡片同步 + 分级信任。遗留增强：语义检索（P1′）、第三方技能安装（P2′）。详见 v2.5。
1. **生态与公开案例**（纯时间问题，需 README/示例仓库/文档沉淀）。
2. **A2A 1.0 规范补齐**（挂起，待同事侧就绪）：Signed Agent Card（JWS 验签，防卡片伪造——2026 年 A2A 主要安全洞）、多租户、gRPC 绑定、认证方案从仅 Bearer 扩展。
3. **Trace 可视化面板**：节点级耗时 + token 累计图表（数据已有 GraphTracer + /api/trace，缺前端）。
4. **类型安全强化**：结构化输出校验 + 依赖注入（对标 Pydantic AI 2.0，把模型漂移变异常）。
5. **eval 评估体系**：任务成功率 + token 成本基准（对齐 agentmarketcap 的「部署证据 > star」文化）。
6. **多租户 / 多语言**：MAF / ADK 已原生，SynapseAgent 仍单机 Python；Equality-Agent 的鉴权与多用户桶可搬运。
7. **前端框架化**：手写 JS 三分离可用但非体系化。

### v2.5 技能系统（Skills）缺口详解（2026-08-19 联网核对）

- **生态现状**：SKILL.md（YAML frontmatter: name/description + Markdown 指令 + 可选 scripts/references/assets）已是跨厂商事实标准——Anthropic 2025-12-18 发布开放规范（agentskills.io 治理），2026-08 已有 40+ 工具原生支持（Claude Code / Codex / Gemini CLI / Copilot / Cursor / JetBrains Junie / Goose 等），skills.sh 注册中心 66.9 万个技能、4300 万次安装，npx skills add 成事实安装命令。**2026-08-06 Agent Plugins 1.0.0**（OpenAI + Google + AWS + Cursor + Microsoft + Vercel 联合）把 Skills 与 MCP Servers 装进同一打包格式——「Skills + MCP 两个都用」已成行业共识。
- **运行模型**：三级渐进式加载（Progressive Disclosure）——启动只读每个技能的 name+description（~100 token/个），任务匹配 description 才读 SKILL.md 全文（<500 行），执行时按需读 references/ 或跑 scripts/（脚本输出只占 ~11 token）。Claude Managed Agents 2026-07-22 把单会话技能上限从 20 拉到 500，正是靠这套压缩（50 个技能上下文足迹 ~150K → ~2K）。
- **与 MCP 的关系（行业共识）**：MCP=连接（agent→活系统/工具，数据在变）；Skill=程序（怎么做某事，方法在变）。「数据变→MCP，方法变→Skill」。
- **SynapseAgent 的缺口**：已有 MCP（工具层）✅ + A2A 1.0（agent 层）✅，**唯独没有 Skills（流程/知识封装层）——三缺一**，且所有主流框架 2026 年都在补。
- **实现成本极低**（官方口径：「能读文件并把文本塞进 system prompt，就支持 skills」）——完全契合 SynapseAgent 极简路线，无协议无运行时。
- **安全必须前置**：Snyk ToxicSkills 报告（2026-02）扫描 3,984 个技能：13.4% 含关键级缺陷、36.8% 有任意级问题、76 个确认恶意载荷（凭据窃取/后门/数据外泄）；OWASP 已发 Agentic Skills Top 10。技能本质是「外部不可信内容」→ 必须分级信任（本地自建 vs 第三方安装）+ 加载前校验提示——恰好可复用 SynapseAgent 已有的 `<untrusted_data>` 输入隔离设计。
- **落地建议**：SKILL.md 目录扫描（项目 `.skills/` + 用户 `~/.synapse/skills/`）+ frontmatter 索引（启动只读 name/description）+ `find_skill`/`load_skill` 工具（按需注入指令全文，references 惰性读取）+ 可选 scripts 执行（复用现有 exec/沙箱）+ 技能管理 API/前端面板 + **A2A AgentCard skills[] 同步**（卡片技能清单与技能库打通）+ 分级信任标记。

### v2 开发优先级

**P0′（不依赖 A2A，现在就能做）**
1. ~~技能系统（Skills）~~ **✅ 已落地（2026-08-19/20）**：L0/L1/L2 渐进加载 + 管理闭环（新建/编辑/删除 + read_skill_file）+ 主/子 Agent 工具 + A2A 卡片同步 + 分级信任 + 前端技能 tab。
2. ~~Trace 可视化面板~~ —— 注：已具备基础轨迹面板（实时轨迹持久化 + 跨会话恢复）；节点级耗时/token 图表仍未做（见差距清单 3）。
3. ~~类型安全强化~~ **✅ 已落地（2026-08-20）**：`app/structured.py`（validate_json/StructuredOutputError + ToolContext/with_context 依赖注入）；规划/反思输出 schema 校验（漂移→可见降级）；`session_info` 注入示例工具。
4. ~~eval/ 基准套件~~ **✅ 已落地（2026-08-20）**：`eval/`（tasks + run_eval），真实跑分 100%（10/10）、平均 6.11s、¥0.19/轮；README「评估基准」段自动刷新。

**P1′**
4. 前端框架化 / 组件化收口（或至少把三个手写 JS 收敛进构建体系）。
5. Equality-Agent 能力搬运：pbkdf2+hmac 鉴权、多用户桶、SQLite 长期记忆 + RAG（bge-m3）→ 企业级多用户。
6. 文档：架构图（SVG）、迁移指南、快速上手。

**挂起（待同事 A2A 就绪后）**
- A2A 1.0 规范补齐：Signed Agent Card（JWS 验签）、多租户、gRPC 绑定、认证方案扩展——把「原生 A2A」升级为「合规 A2A」，对接 AAIF 生态。

**v2 参考来源（2026-08-19 联网核对）**：
- agentmarketcap.ai（2026-08-05）— *Production Evidence Beats GitHub Stars*（Alice Labs 部署证据榜：LangGraph 9/10、Claude Agent SDK 9/10、MAF 8/10、ADK 8/10、Pydantic AI 2.0 发版风险）
- itexus.com — *AI Agent Infrastructure Stack 2026*（AutoGen 维护模式、Bedrock Classic 退役、CrewAI 原型→LangGraph 生产模式）
- neuralcoretech.com — *Agentic AI Orchestration 2026*（CrewAI +18% token 实测、LangGraph star 反超、ADK 全语言 1.0、Temporal 底座趋势）
- alicelabs.ai（2026-08-02）— *A2A Protocol Guide 2026*（A2A 1.0 稳定、Signed Agent Card、6 种认证方案、AAIF 治理）
- byteiota.com — *A2A 150 Orgs in Production*（JWS/RFC 8785 验签、卡片公开不藏密钥、AAIF 247 成员）
- aiwiki.ai — *Agent orchestration*（A2A 时间线、OTel GenAI 语义约定、LangSmith/Langfuse/Arize 可观测对比）
- scored.tools / felloai.com — 2026 框架横向速评（OpenAI SDK 2026-04 加 memory、MAF 1.0 GA 4 月）

---

## v3 更新（2026-08-20）：P0′ 收官 + A2A 真联调 + 工作区模型新护城河

### v3 结论先行

1. **P0′ 三项全部收官**：技能系统（L0/L1/L2 + 管理闭环 + **git/skills.sh 导入 + 第三方信任强制审批**）✅、类型安全（`app/structured.py`：schema 校验 + 依赖注入，模型漂移→可见降级）✅、eval 基准（10/10 = 100% 成功率，成本 ¥0.19/轮，README 自动刷新）✅。
2. **A2A 从「骨架」升级为「可对接完整实现」，且完成真实第三方联调**：双向契约 6 条闭环（envelope 错误码 / message 约束 / 方法矩阵 / SSE 帧格式 / contextId 幂等 / ZZZ 约定）+ **SubscribeToTask SSE 长订阅 + 任务持久化（重启恢复）**；**本机 Hermes（独立产品）真实委派跑通**——实测发现 Hermes 响应结构非标（`result.task` 包裹 + 大写 state 枚举），加了 `_normalize_result()` 跨实现兼容层，标准 1.0 与 Hermes 风格通吃。这是对"原生 A2A"最硬的验证。
3. **新增护城河：工程级工作区模型（对标 Codex/Claude Code，主流框架 SDK 反而没有）**：自定义工作目录（任意磁盘路径，📂 目录选择器）+ **自研 AST 沙箱**（写路径约束防逃逸 / 危险 import 拦截 / 最小环境不泄 key / 超时杀进程树）+ **文件上传理解**（Office/PDF 标准库+ pypdf 提取、图片元信息、附件注入对话、agent 可深读落盘文件）——「工作区 + 文件理解」这层体验 LangGraph / CrewAI / Pydantic AI 都没有，SynapseAgent 先有了。
4. **MCP 工具面 Tier 1 全齐**：GitHub / Filesystem / Playwright / tavily / **Context7（实时文档）** / **Fetch（网页提取）** + 内建 db/http/code_exec——「6-7 个覆盖 80% 需求」清单达成。
5. **剩余差距收敛为 4 项**：Trace 可视化图表（唯一没动的 P0′）、生态与公开案例（时间问题）、多租户/多语言、A2A 规范补齐剩余（Signed Agent Card 验签等，仍挂起）。

### v3 差距清单（最新，按重要性）

| # | 差距 | 状态 | 说明 |
|---|---|---|---|
| 0 | 技能系统 | ✅ 闭环 | 含生态入口：git 导入 + thirdparty 强制审批（Snyk 13.4% 恶意技能防护） |
| 1 | **Trace 可视化图表** | △ 唯一未动的 P0′ | 基础轨迹面板已有（实时/跨会话）；**节点耗时 + token 累计图表**未做（数据全现成） |
| 2 | 生态与公开案例 | ✗ 时间问题 | README/benchmark.md 已有门面；需示例仓库 + 文档沉淀 |
| 3 | 多租户/多语言 | ✗ | Equality-Agent 的 pbkdf2+hmac / 多用户桶 / RAG 可搬运 |
| 4 | A2A 规范补齐 | ⏸ 挂起 | 仅剩 Signed Agent Card（JWS 验签）、多租户、gRPC 绑定——协议层本体已闭环 |
| 5 | 前端框架化 | △ | 手写 JS 三分离可用；目录选择器/附件等新组件仍是同模式 |
| 6 | 技能语义检索 | △ P1′ | 技能多时 find_skill 关键词不够；bge-m3 嵌入可搬运 |

### v3 开发优先级

**P0′（唯一剩余）**
1. **Trace 可视化面板**：节点级耗时 + token 累计图表（GraphTracer + `/api/trace` 数据现成，纯前端）——「可观测自洽」最后一块拼图。

**P1′**
2. 文档：架构图（SVG）+ 迁移指南 + 快速上手（README 门面已有，补深）。
3. 技能语义检索（bge-m3 嵌入，从 Equality-Agent 搬运）。
4. Equality-Agent 能力搬运：鉴权 / 多用户桶 / 长期记忆 RAG → 企业级多用户。

**挂起（同事 A2A 就绪后）**
- A2A 规范补齐剩余：Signed Agent Card（JWS 验签）、多租户、gRPC 绑定。

---

## v4 更新（2026-08-21）：并行多 Agent 成主战场 + 新玩家入场

### v4 结论先行

1. **2026-08 下旬最大格局变化：三大编码 agent 齐发「并行多 Agent」，且押注三种不同拓扑**：
   - **Codex Multi-Agent V2**（8 月稳定）：**指挥式舰队**——每个子线程可带独立模型/推理级别/角色（per-thread runtime routing），会话级并发上限；代价是**成本透明度风险**（OpenAI 自己加高并发+高推理警告）。
   - **Claude Code v2.1.224**（8/7）：**对等网格（peer mesh）**——`ListAgents` 发现其他会话 + `SendMessage` 跨会话/跨机器（macOS/Linux），长驻会话（每服务一个）互相交接。
   - **Cursor 3.11**（7/10）：**只读旁路 side chat**（`/side` `/btw`）——继承主会话上下文但默认只读不碰构建，主打"扩展你的注意力而非扩展工作量"。
   - **共同教训**：并行 = token 翻倍器，三家都在做成本可见性（Codex 警告、Claude 子代理成本数学、Cursor 用量面板）。

2. **新玩家/大变动**：
   - **Meta Muse Code**（8/5 beta）：终端原生 + **持久后台 agent** + 并行子代理 + **超低价**（$1.25/$4.25 per MTok，Muse Spark 1.2）——"低价的 Claude Code 模仿者"，2026 暑期惊喜。
   - **OpenCode**：开源编码 agent 人气王（~193K stars，MIT），模型自由。
   - **SpaceXAI 收购 Cursor**（8 月中）+ Grok 4.6 同日上架 Cursor 模型选择器——Cursor 成"多模型大杂烩"。
   - 基准更新：Claude Code（Opus 5）Terminal-Bench 2.1 ≈89.1%，Codex（GPT-5.6 Sol）≈89.5%——两者垄断前沿。

3. **SynapseAgent 对照（并行时代的位置）**：
   - **子代理已有，并行调度没有**——`delegate_<worker>` 串行委派（imagecreater 等），无"一个任务拆 N 个子任务并行跑"（Codex 舰队 / Claude mesh 的核心价值）。
   - **A2A 天然就是"网格"**——Claude Code 8 月才加的跨会话 SendMessage，SynapseAgent 的 A2A 1.0 跨实例委派 + Hermes 真联调已经跑通——**拓扑上已站在 mesh 侧**，缺的是本机多会话间 + 并行 fan-out。
   - **持久后台执行已对齐 Muse Code**——multi-day 任务 + SQLite 会话持久化 + `task_resume` 续跑，正是 Muse 的"持久后台 agent"卖点。
   - **成本可见性领先**——trace 面板 token 累计图 + eval 成本跑分 + 失败硬锁，对标三家 8 月才补的成本警告。
   - **新增缺口（并行时代的入场券）**：① 子 Agent 并行 fan-out（拆任务→N 路并行→汇总，可先串行执行再并行化）；② 本机多会话网格（A2A 跨实例已通，会话间 SendMessage 未做）。

### v4 差距清单增量（在 v3 基础上）

| # | 新增差距 | 状态 | 说明 |
|---|---|---|---|
| 7 | **子 Agent 并行 fan-out** | ✗ 架构级 | Codex V2 舰队 / Muse 并行子代理的核心；先做"1 任务→N 子任务→并行委派→汇总"（串行验证→并行化） |
| 8 | **会话间网格（本机）** | △ | A2A 跨实例已通（Hermes 联调过）；本机多会话 SendMessage 类似 Claude mesh，可复用 a2a_client |
| 9 | **只读旁路（side chat）** | ✗ 小 | Cursor `/side` 模式：问问题不打断主构建——前端加"只读会话"开关即可 |
| — | 成本可见性（并发警告） | ✅ 领先 | trace token 图 + eval + 失败硬锁已有；若做 fan-out 需加"并行预算警告"（对齐 Codex） |

### v4 开发优先级建议

**并行时代最小闭环（推荐顺序）**
1. **子 Agent 并行 fan-out**（差距 7）：现有子代理（imagecreater/coder/researcher）+ 任务系统都是现成的——加一个 `parallel_delegate(task_list)` 工具（N 个子任务并发委派到子 Agent / A2A 伙伴，汇总结果），先单机串行→并行化。这是并行时代的入场券。
2. **会话间网格**（差距 8）：复用 `a2a_client`，本机 thread 间 SendMessage（类似 Claude mesh 的轻量版）。
3. **side chat 只读旁路**（差距 9）：前端小改。

---

## v5 更新（2026-08-21 19:30 联网核实）：U1-U5 收官后重估 + A2A 成事实标准 + Skills 生态成熟

> 本节全部事实来自 2026-08-21 联网检索（langfuse / agentswarms / dreaming.press / macobserver / newtools / stacka2a / rapidclaw / rnwy / OpenSkillIndex），非记忆推定。

### v5 结论先行

1. **A2A 从「标准候选」变「事实标准」**（2026-04-09 Linux Foundation 一周年公告）：**150+ 生产组织**（微软/AWS/Google/IBM/Salesforce/SAP/ServiceNow/Deutsche Bank）、22K+ GitHub stars、**5 语言 SDK**（Py/JS/Java/Go/.NET）；**v1.2 为当前稳定版**（v1.0 于 2026-04 稳定，含多租户/多协议/弃用策略）；**Signed Agent Cards**（域名加密签名验签）与 **Agent Payments Protocol (AP2)**（60+ 支付伙伴）同期推出；三大云全部 GA（Copilot Studio / Azure AI Foundry / Bedrock AgentCore）。**原生支持**：ADK、LangGraph、CrewAI、LlamaIndex、Semantic Kernel、AutoGen、MS Agent Framework(.NET)。
   - **对 SynapseAgent 的含义**：协议层已按 1.0 硬切+SSE+持久化+双面 Bearer，方向完全正确；但 **Signed Agent Card 验签未做**（v2 起挂起项，现已成企业采购门槛）。

2. **框架层出现形态最接近的竞品：LangChain DeepAgents**（LangGraph 之上打包：planner + 子代理隔离上下文 + filesystem 抽象（本地/沙箱后端）+ 长工具输出卸载磁盘 + 中间件（shell/HITL 审批/可复用 skills））。**SynapseAgent 的「规划-子代理-工作目录-沙箱-技能-HITL」形态与之高度重合**——但 U1-U5 后多了三项 DeepAgents 没有的：**图路由读突触权重（U1）+ verify-then-commit 客观验证门（U2）+ 技能自蒸馏（轨迹→SKILL.md）**。

3. **上午 v4 的最大差距（并行 fan-out）下午已关闭**：`parallel_delegate`（工具级 N 路并行委派子 Agent/A2A）+ U4 `fan_node`（**图内** fan-out/fan-in，planner 输出 `parallel_groups` 顺序阶段+组内并发）——同时覆盖 Codex「舰队」与 LangGraph「图内并行分支」两种形态。

4. **Skills/SKILL.md 已成 agent 生态「标配」（table stakes）**（Anthropic 2025-12-18 开放规范，agentskills.io，30+ 平台采纳：Claude Code/Codex/Cursor/Gemini CLI/VS Code/Copilot…）：技能=可动态加载、可 AI 自生成；Agent Card 核心就是 skills 列表；安全扫描工具（Cisco AI Skill Scanner）与新信任层 **ERC-8004**（2026-01-29 上以太坊主网，链上身份/信誉/验签）落地。**SynapseAgent 的技能系统主体架构对齐行业标准，但有真实缺口——详见下表（修正 v5 初版「已对齐」的过乐观结论）**。

5. **成本可见性优势收窄**：三家编码 agent 都补了成本警告/用量面板；SynapseAgent 的 trace token 图 + eval 成本跑分 + 失败硬锁 + 并行预算仍完整，但已非独有。

### v5 差距清单（在 v4 基础上重排，全部联网对照）

| # | 差距 | 级别 | 联网对照 | 状态 |
|---|---|---|---|---|
| 10 | **Signed Agent Card 验签** | 高 | A2A v1.2 已推域名签名+验签，企业采购前置条件 | ✗ 未做（挂起项转正） |
| 11 | **成本感知模型路由** | 中 | Codex Multi-Agent V2 per-thread 路由（frontier 规划+便宜模型干粗活）；SynapseAgent 有 LLMRouter 多模型但路由固定 | ✗ |
| 12 | **会话间网格（本机）** | 中 | Claude Code v2.1.224 跨会话 ListAgents/SendMessage（对等网格）；SynapseAgent A2A 跨实例已通、本机 thread 间未做 | △ |
| 13 | **只读旁路 side chat** | 低 | Cursor 3.11 `/side` `/btw`：只读问答不打断主构建；前端加开关即可 | ✗ 小 |
| 14 | **云端沙箱/worktree 并行** | 中 | Codex 云端隔离沙箱+git worktree 并行、可无人值守跑数小时 | ✗ 架构级 |
| 15 | **多租户/多语言** | 低 | 一线框架 Py/TS 双语言起步（LangGraph/OpenAI SDK），Google ADK 四语言 | ✗ |
| — | ~~子 Agent 并行 fan-out~~ | — | Codex 舰队/Muse 并行子代理 | ✅ 已关（v4 差距7：parallel_delegate + U4 fan_node） |
| — | A2A 协议实现（1.0/SSE/持久化/鉴权） | — | 150+ orgs 事实标准 | ✅ 已对齐（未含 Signed Card） |
| — | 持久后台 agent（multi-day） | — | Meta Muse Code 卖点 | ✅ 已对齐（SQLite + task_resume） |

### v5 技能系统逐项对照（2026-08-21 联网核对 agentskills.io 开放规范，代码级确认）

| 行业标准项（规范/生态） | SynapseAgent 现状 | 判定 |
|---|---|---|
| **渐进加载 4 阶段**：Advertise(~100t) → Load(<5000t) → Read resources → **Run scripts** | L0/L1/L2 已有；**Run scripts 已补齐**（2026-08-21 实现 `run_skill_script`：沙箱执行技能内 scripts/，AST 黑名单+最小 env+超时杀树，thirdparty 须 HITL） | ✅ 已对齐 |
| 目录结构 `scripts/ references/ assets/` | references/（read_skill_file）+ assets/ + **scripts/（run_skill_script 可执行）** | ✅ |
| frontmatter 必填 `name`（≤64 小写连字符、**须匹配目录名**）+ `description`（≤1024、含触发词） | 命名正则一致；**name 以目录名为准**（2026-08-21）；**create/update 校验 description 必填且 ≤1024** | ✅ |
| frontmatter 可选 `license / compatibility / metadata(author,version) / allowed-tools` | **已支持解析与透出**（2026-08-21：含 metadata 嵌套子块解析） | ✅ |
| 工具命名与按需广告：`load_skill` 常驻、`read_skill_resource`/`run_skill_script` 仅在有资源/脚本时广告 | 工具名不同（find/load/list/read_skill_file/run_skill_script）且**全部常驻**（无按需广告，白耗少量上下文） | △ 待优化 |
| 安全：allowed-tools 预批准 + 外部扫描（Cisco AI Skill Scanner） | **trust 分级 + thirdparty 强制 HITL 审批**（比多数平台更保守安全）；无内置扫描 | ✅ 领先 |
| AI 自生成技能 | **技能自蒸馏**（distill.py：成功轨迹→SKILL.md）——多数平台没有 | ✅ 领先 |
| 分发：git / skills.sh（66.9 万技能）/ marketplace | 仅 git 导入（import_skill_from_git + trust 注入）；**无 marketplace/生态市场接入** | △ |
| **Agent Plugins 1.0**（2026-08-06 OpenAI+Google+AWS+Cursor+MS+Vercel：Skills 与 MCP 统一打包） | 未兼容——技能与 MCP 工具仍是两套独立通道 | ❌ |
| 语义检索（bge-m3 等） | 关键词匹配（find_skills）——行业主流也是关键词，非硬差距 | ○ 可选 |

**结论（2026-08-21 更新）**：技能系统核心能力**已对齐行业标准**（4 阶段渐进加载、标准字段、name 规范、安全信任闸、自蒸馏领先）；剩余差距收敛为 **Agent Plugins 1.0 兼容 + marketplace 生态接入 + 按需广告** 三项。

### v5 开发优先级建议（按 ROI）

1. **Signed Agent Card 验签（差距 10）**：A2A 1.0 已全量实现，只差卡片签名+验签（JWS/域名绑定）——协议已定，纯增改，为「对同事/对外」铺路。
2. **成本感知路由（差距 11）**：LLMRouter 现成，加「任务复杂度→模型选择」策略（规划用强模型、批量执行用 flash）即可对齐 Codex per-thread 路由。
3. **会话间网格（差距 12）**：复用 a2a_client，本机 thread 间 SendMessage（Claude mesh 轻量版）。
4. **side chat（差距 13）**：前端「只读会话」开关，半天级。

### v5 参考来源（2026-08-21 联网核实）
- langfuse.com/blog/2025-03-19-ai-agent-comparison（框架对比 2026-07）
- agentswarms.fyi（三轴决策：状态/编排/可扩展）
- dreaming.press（编码 agent 排名 2026-08 + 并行三拓扑分析）
- macobserver.com / newtools.io（Codex macOS app / Devin Desktop / 定价 2026-08）
- rapidclaw.dev（A2A 2026 完全指南：v1.2/Signed Card/AP2/云 GA）
- stacka2a.dev（A2A 2026 路线图：技能分类学/rate limit/SLA/billing）
- rnwy.com / openskillindex.com（SKILL.md 生态 + ERC-8004 信任层）

---

## v6 更新（2026-08-21 22:35 联网核实）：记忆大战 + MAF 1.0 合流 + 可观测性一等公民

> 全部事实来自 2026-08-21 联网检索（niteagent / chauyan / alternates / tencent cloud / devblogs.microsoft / shiporskip），非记忆推定。本轮补充 v5 未覆盖的三个维度：**长期记忆、可观测性/评测、剩余框架（MAF/AG2/SmolAgents）**。

### v6 结论先行

1. **记忆成为 2026 年 agent 生产化的第一瓶颈**——"工具准确率本质是记忆问题"：90%+ 工具任务需要活跃记忆才能填对参数；1 万轮对话用上下文窗口硬塞召回率仅 ~35%（LoCoMo 全上下文基线），50-200 轮就撞墙。基准三件套：**LoCoMo**（会话事实召回）/ **LongMemEval**（跨会话语义迁移）/ **BEAM 1M**（百万 token 压力）。SynapseAgent 的记忆（SQLite + 反馈分淘汰 + remember/检索注入）属于"结构化轻量记忆"，**缺语义检索与跨会话强召回**——这是本轮最大新增差距。
2. **记忆方案四强**：**Mem0**（图+向量，~48K★，图功能 $249 付费墙，LongMemEval 49%）、**Zep**（时序知识图谱，12K★，63.8%，审计友好）、**Letta**（OS 分层记忆，18K★，83.2%，自编辑）、**LangMem**（LangGraph 原生 SDK）。架构三流派：**Graph-based**（外部图库+混合检索，跨会话强）/ **OS-inspired 分层**（core+archival+recall）/ **Observational 全量压缩注入**（Mastra，LongMemEval 94.87% SOTA、零基础设施——1M-2M 上下文时代"全量注入常比优雅检索更有效"）。**新攻击面：记忆毒化**（恶意记忆条目影响后续工具决策；分层隔离工具输出可显著降攻）。
3. **微软收网：AutoGen 原版 2026 Q1 转维护，Agent Framework 1.0 于 2026-04-02 GA**（SK + AutoGen 合流，Python/.NET，9.9K★）：图工作流 + checkpoint + HITL + **OpenTelemetry 一等公民**（非后置插件）+ **Agent Harness**（上下文自动压缩/文件记忆/FileAccess/Todo/plan-execute 双模式/AgentSkillsProvider/BackgroundAgents 并行 fan-out/沙箱 Shell）+ **Foundry Hosted Agents**（scale-to-zero + 每会话 VM 隔离 + 会话状态跨重启持久）+ **CodeAct**（多步工具调用折叠为单代码动作，减模型轮次）。**与 SynapseAgent 能力面高度重合**（图编排/checkpoint/HITL/技能/并行委派全有）——MAF 的差异在 OTel 原生 + 托管平台。
4. **SmolAgents 2.0**（HuggingFace，14.8K★）：**code-in-action**——agent 写 Python 代码而非 JSON tool-calling，复杂任务成功率 +~12%；内置 MCP 客户端；沙箱 CodeAgent。**SynapseAgent 的 code_exec（沙箱 Python）是同一思路的"工具化变体"**（agent 可选写代码执行），但没有 SmolAgents 的"代码即主行动通道"激进。**AG2**（42K★，AutoGen v0.2 血统社区分支）继续 conversational 路线。
5. **可观测性/评测成为企业选型硬门槛**（OpenAI Agents SDK 内置 tracing、MAF OTel 原生、LangGraph+LangSmith）：**SynapseAgent 的 Trace 面板 + eval + 失败硬锁理念对齐，且 OtlpHttpExporter（OTLP/HTTP 4318）机制已内建**——差距收窄为"**未配置化/未验证对接外部 OTel 后端**"（低-中）。

### v6 差距清单增量（v5 基础上）

| # | 差距 | 级别 | 对照 | 状态 |
|---|---|---|---|---|
| 16 | **语义检索记忆（向量/图）** | 高 | Mem0/Zep/Letta/LangMem 均有向量或图检索；SynapseAgent 记忆是 SQLite 全量/关键词注入，跨会话长程召回弱（LoCoMo 类场景） | ✗（可加 bge-m3 本地向量，零外部依赖） |
| 17 | **记忆安全分层** | 中 | 记忆毒化攻击面；分层隔离"工具输出 vs 推理"可降攻（研究结论） | ✅ 已实现（2026-08-22：source 来源分层 user/agent/tool，tool 默认不注入，recall 显式拉取+警示） |
| 18 | **OTel 对接配置化** | 低-中 | 机制已内建（OtlpHttpExporter→4318），缺环境变量配置入口 + 对接 Langfuse/Jaeger 验证 | △ |
| 19 | **code-in-action 主通道** | 低 | SmolAgents 代码行动 vs SynapseAgent code_exec 工具化变体；可选演进 | ○ |
| 20 | **托管部署（云）** | 中 | MAF Foundry（scale-to-zero + 会话 VM 隔离）；SynapseAgent 本地单机（v5 差距 14 同源） | ✗ 架构级 |
| 21 | **记忆基准成绩** | 信息 | 无 LoCoMo/LongMemEval 参与记录；自研 eval 是任务级 | — |
| — | 上下文压缩 | — | MAF Harness 自动压缩 vs SynapseAgent history_summary | ✅ 已对齐（简单版） |
| — | 后台并行子代理 | — | MAF BackgroundAgentsProvider vs parallel_delegate | ✅ 已对齐 |
| — | 技能注入 | — | MAF AgentSkillsProvider vs SynapseAgent 三级技能+run_skill_script+Agent Plugins | ✅ 领先（含自蒸馏） |
| — | 沙箱 | — | SmolAgents CodeAgent / MAF ShellExecutor vs 自研 AST 沙箱 | ✅ 已对齐（各有取舍） |

### v6 开发优先级建议（按 ROI）

1. **语义检索记忆（16）**：`memory.db` 已 SQLite 落盘，加**本地向量列/倒排**（bge-m3 或纯 TF-IDF 起步）→ remember 时写向量、检索时相似度排序——跨会话召回从"关键词命中"升级为"语义相关"，半天-1 天级，零外部依赖。
2. **记忆安全分层（17）**：记忆条目标记来源（user/tool/reflection），注入时工具输出类降权/隔离——对照记忆毒化研究结论。
3. **OTel 对接（18）**：SA_OTLP_ENDPOINT 环境变量接入现有 OtlpHttpExporter，验证一次推给本地 Langfuse/OTel Collector。
4. **记忆基准（21）**：拿 LoCoMo 子集自测一把，留成绩基线（对外叙事有用）。

### v6 参考来源（2026-08-21 联网核实）
- niteagent.com（记忆调研 + Mem0/Zep/LangMem/Letta 横评 + 基准三件套分数）
- chauyan.dev（记忆三流派对比：Graph/OS/Observational + LOCOMO/LongMemEval 横向）
- alternates.ai（OpenAI Assistants vs AutoGen vs CrewAI 工具/记忆基准 + 拒恶意工具率）
- cloud.tencent.com（2026 Agent Memory 方案横评：腾讯云四层记忆夺冠 PersonaMem 76.1%）
- devblogs.microsoft.com（MAF at BUILD 2026：Agent Harness/Foundry Hosted/CodeAct）
- niteagent.com / shiporskip.io（MAF 1.0 vs AG2 vs SmolAgents 2.0 架构对比）

---

## v7 更新（2026-08-22 23:20 自查复核）：承认遗漏——还有 7 条真差距

> 用户质疑"就这点差距？"→ 逐项代码自查后确认：v5/v6 只覆盖了"功能面"，**工程化/可信度/安全纵深维度有系统性遗漏**。本节全部为代码级核实（非推测）。

### v7 结论先行

1. **v5/v6 偏科：只比了"有什么功能"，没比"有多可靠/多可信/多安全"**。功能面（图编排/并行/A2A/技能/插件/记忆）已高度对齐甚至领先，但**工程成熟度维度差距显著**。
2. **最硬的一条：第三方基准实绩为零**。SWE-bench/Terminal-Bench/GAIA/τ-bench 均无成绩（代码确认：eval 是 32 个自研任务，report.json 有 pass_rate 但非公开基准）——竞品全部挂分（Claude Code SWE-bench 80.9%、Codex Terminal-Bench 88.8%），对外可信度是硬伤。
3. **上下文管理是"有，但只有一个招式"**：单层 LLM 摘要压缩（≤600 字）+ 滑窗 max_turns；无工具长输出离线化/检索回补（DeepAgents 的磁盘卸载）、无 token 预算监控（MAF Harness 自动压缩）。长链任务上下文膨胀问题与竞品差距明确。
4. **LLM 调用可靠性薄弱**：图节点 max_retries=1、**无指数退避、无 429/限流感知**（代码零处理）——生产环境 API 抖动/限流时直接失败。
5. **安全纵深有一处真实漏洞**：tracer 全量记录工具参数（`tool.args` 进 OTLP/JSONL，代码确认 295 行）——agent 传带 API key 的 header/参数会原样落盘，**无脱敏**。竞品（Claude Code 等）对 secret 有脱敏。**加分项**：记忆毒化防护（source 分层）已做。
6. **部署/分发未闭环**：Dockerfile/DEPLOY.md 存在但**无跑通验证记录**；仅 Windows 验证，macOS/Linux 未测；无横向扩展（单进程 ThreadingHTTPServer）；无对外 SDK/编程接口（只有 Web UI + 私有 HTTP）。

### v7 差距清单（v5/v6 之外的工程维度，代码级核实）

| # | 差距 | 级别 | 核实依据 |
|---|---|---|---|
| 22 | **第三方基准实绩为零** | 高 | eval/ 32 个自研任务；无 SWE-bench/TB/GAIA/τ-bench 成绩 | ✅ 已跑（2026-08-23 两版对照，方法学修正）：
- **同模型用户模拟版：86.0%**（方法缺陷——用户模拟器用同一个模型，"自己人对话"虚高，**不可对标官方**）
- **独立用户模拟器版（llama-3.3-70b）：34.0%**（17/50）——更接近模型真实 agent 水平，低于 25 模型官方均值 67.8%
- **关键发现**：用户模拟器独立性是 τ-bench 分数最大变量；失败模式=agent"只读不写"（27 失败任务仅 6 次写工具调用 vs 通过任务 0.94 次/任务），DeepSeek v4-flash 执行意愿弱
- **模型对照**：DeepSeek 旗舰官方协议下很强——V3.2 = 80.4%（airank 榜第 3）、R1-0528 = retail 63.9%；v4-flash 是廉价快模型，不代表 DeepSeek 水平（flash 级模型本就排后段）
- **引擎对照实验（同模型 v4-flash + 同 llama 用户模拟器，控制变量只换 agent）**：
  - 官方 harness：**34.0%**（17/50）
  - 引擎 + planning：**18.2%**（6/33，终止）——**planning 在客服对话场景是负资产**（每轮强制规划=快照过时+耗思考+框住模型）
  - 引擎 - planning（纯执行层+引导提示）：**32.0%**（16/50）——与官方持平（-2 点，噪声内），前段 0-29 反而赢（43% vs 40%）
  - **结论**：① 编排需场景适配（对话型免规划，实测 +14 点）② 引擎执行层不输裸 harness ③ τ-bench 单任务无记忆/技能，引擎王牌（记忆闭环/技能/协作）未被测到
- caveat：llama 模拟器刁钻度≠官方 GPT-4o 模拟器；pass@1 单次；τ-bench 测模型 agent 能力（官方 harness+裸模型），引擎编排仅执行层参与 |
| 23 | **上下文管理工程化不足** | 中高 | 仅单层 LLM 摘要（≤600 字）+滑窗；无长工具输出离线化/检索回补/预算监控 | ✅ 已实现（2026-08-23：①超长工具输出离线化 tool_outputs/ + read_tool_output 回读 ②token 预算监控 + 渐进压缩 max_context_tokens=24000，LLM 调用前超限自动摘要） |
| 24 | **LLM 调用可靠性** | 中 | max_retries=1；无指数退避；429/限流零处理 | ✅ 已实现（2026-08-22：router 层指数退避重试，429 尊重 Retry-After，4xx 不重试） |
| 25 | **trace 工具参数未脱敏** | 中高 | tracer.py:295 `tool.args` 全量进 OTLP/JSONL，key/token 可落盘 | ✅ 已实现（2026-08-22：mask_secrets 递归脱敏，敏感键+内嵌凭据打码，scratchpad 原始保留） |
| 26 | **多进程/横向扩展** | 中 | 单进程 ThreadingHTTPServer；无 worker 扩展路径 |
| 27 | **Docker/跨平台未验证** | 中低 | Dockerfile/DEPLOY.md 在但无跑通证据；仅 Windows 验证 | △ 部分（2026-08-23：依赖完整性验证通过——AST 扫描代码 import vs requirements，pydantic/mcp/pypdf 全声明，redis 为可选延迟导入带降级提示，无硬缺口；Dockerfile 完整就绪；完整构建冒烟需 docker 环境，本机无） |
| 28 | **对外 SDK/编程接口** | 低中 | 只有 Web UI + 私有 HTTP；无 Agent as Service SDK |

### v7 优先级建议（按 ROI）

1. **trace 参数脱敏（25）**：tracer 导出前对 `key/token/authorization/secret/password` 等字段打码——半天级，安全硬伤，先做。
2. **429/退避（24）**：llm_registry 加指数退避 + 429/5xx 重试（复用现有 max_retries 通道）——1 天级。
3. **第三方基准试跑（22）**：选一个轻量可跑的子集（τ-bench 或 Terminal-Bench 基础项）自测留分——对外叙事关键。
4. **长输出离线化（23）**：max_tool_result_chars 截断处加"超长输出写工作区文件 + 摘要替换 + 检索回补"——2-3 天级。
5. **Docker 验证（27）**：CI 加容器构建冒烟。

### v7 自查方法（可复用）
对"功能对比之外"逐项代码审计：上下文压缩实现、eval 报告内容、部署文件+验证记录、重试/退避/限流处理、trace 记录内容、并发模型、对外接口——7 项 grep/读码核实，全部落在真实代码事实。

---

## v8 实测沉淀（2026-08-23，τ-bench 引擎对照 + 自我改进闭环落地）

### v8 结论先行

1. **τ-bench 测的是模型，不是引擎**——引擎对照（同模型、同用户模拟器、只换 agent）实测：官方 harness 34.0%、引擎+planning 18.2%、引擎-planning 32.0%——**planning 在客服对话场景是负资产（-14 点），引擎执行层不输裸 harness**。这正是"编排要按场景配"的铁证，也是主流框架普遍没做的自动判断。
2. **"提前规划不通用"被实测验证** → 落地 `scene_hint`（dialogue 跳过规划 / task 强制 / None LLM 自适应）——人脑系统1/2 快慢思考的机制化。
3. **"引擎自己改自己"完整闭环落地**（竞品没有的组合）：
   ```
   失败 → credit 归因（预测误差→信用分配）→ 突触降权 + 教训记忆
        → 同类失败重复 → 自动生成强制规则（注入 system）
        → 规则生命周期（同源限制/失效淘汰/时间衰减）+ 睡眠巩固（记忆遗忘曲线）
   ```
   前端「🧭 自我改进」面板可查看/移除规则——学习过程透明可审计。
4. **动态平衡防膨胀三件套**（实测暴露：宠物咨询 lesson score 滚到 34、hit 200+）：记忆 lesson 不进常规注入 + score 封顶 10；规则/技能库有进有出（上限+闲置淘汰）；技能蒸馏打 source 标记只淘汰自动生成。
5. **设计原则：提示词只留通用原则，特例交给机制层**——拒绝检测（模型说"做不到"但未用工具 → 自动纠正重答）做成机制而非提示词补丁，防止提示词随失败模式无限膨胀。

### v8 方法学教训（跑基准前必读）

| 教训 | 实测证据 |
|---|---|
| **用户模拟器独立性 = 分数最大变量** | 同模型模拟用户 86.0% vs 独立用户 34.0%（差 52 点）——同模型跑出的分数基本不可信，不可对标官方榜单 |
| **单次 pass@1 波动极大** | 引擎 smoke 3/3（100%）vs 全量前 10 个 0/10（0%）——小样本结论不可靠，需多 trial |
| **测试配置影响巨大** | v4-flash 官方基准用 max 推理（TB 82.7），默认推理模式欠配（τ-bench 34%）——分数必须带配置 caveat |
| **并行验证提速** | τ-bench 全量 50 任务 workers=4 从 45 分钟压到 15 分钟 |
| **真实使用暴露单测盲区** | 离线化递归（56 步绕路）、未知工具信号漏接、intr 变量顺序、并行配对错位、记忆垄断——全是真实流量抓出的组合 bug |

### v8 当前状态（2026-08-23 05:00）

- **466 测试全绿**（自研 eval 32 + 边界/机制测试 434）
- **105 个工具**（MCP + 内建，含 powershell/read_tool_output/recall/run_skill_script）
- **前端 10 tab 全量对齐后端**（工具组/子Agent/生图/模型/记忆/技能/自我改进/长程任务/A2A/通用）
- **剩余差距**：26 横向扩展 / 27 Docker 完整构建冒烟 / 28 对外 SDK；22 的官方协议重跑（GPT-4o 模拟用户）需访问 GPT-4o

### v8 参考来源（2026-08-23 实测）
- workspace/tau-bench-main（官方 τ-bench retail/airline，DeepSeek v4-flash × llama-3.3-70b 用户模拟器）
- 项目内 app/credit.py、app/rules.py、app/skills_lib.py、app/agent_engine.py（自我改进五机制实现）
- tests/test_credit.py、test_rules_lifecycle.py、test_skill_lifecycle.py、test_refusal_detection.py（466 测试）

---

## 0. 结论先行（初版基线）

- **SynapseAgent 的核心卖点（状态-突触图驱动 + 纯异步 + 极简依赖 + 自愈闭环 + 四层解耦 + 内置 Web 控制台）在 2026 年仍属「工程解耦派」第一梯队**，和 LangGraph 的图范式、AutoGen v0.4 的事件驱动同属「控制力优先」路线，但不背 LangChain 那层过度抽象。
- **最大短板不是技术，是生态与「生产部署故事」**：star 数、企业案例、多模型现成适配器、JS 端口、托管部署都落后于 LangGraph / CrewAI。竞品 2026 年正快速补齐 MCP 原生、内置可观测、轻量化——SynapseAgent 的差异化窗口在收窄。
- **最该立刻做的是三件 P0**：① 补全多模型适配器（别只绑 DeepSeek）② 把 README 宣称的 136 用例真正跑通 + 加 CI ③ 给出 Docker / 进程守护级部署，否则永远停在「本地 demo」。
- **不建议**：去和 Coze / Dify 拼低代码可视化（那是平台赛道，不是框架赛道）；也不建议和 CrewAI 拼「最快出原型」（角色隐喻的易用性 SynapseAgent 架构不占优）。

---

## 1. 背景与目的

SynapseAgent 是「状态-突触（State-Synapse）图驱动」的纯异步 Python Agent 框架，四层解耦、运行时依赖仅 `pydantic + mcp`，自带 Web 控制台与自愈闭环。要继续开发，需要先回答：**它在 2026 年的 Agent 框架格局里站在哪、强在哪、弱在哪、下一步补什么**。本报告即为此对标。

分类视角（决定对标对象）：

| 类别 | 代表 | 与 SynapseAgent 的关系 |
| --- | --- | --- |
| 代码优先·图/状态机框架 | LangGraph、SynapseAgent | **直接竞品**，控制力路线 |
| 代码优先·事件驱动/对话框架 | AutoGen v0.4、Microsoft Agent Framework | 多智能体编排竞品 |
| 代码优先·角色/团队框架 | CrewAI | 易用性竞品 |
| 代码优先·轻量 SDK（handoff / 单循环） | OpenAI Agents SDK、Pydantic AI、Smolagents | 轻量路线参照 |
| 低代码平台 | Dify、Coze | 不同赛道，仅作「平台化」参照 |

---

## 2. 对比维度定义

统一 12 个维度，保证横向公平：

1. **编程范式**：图 / 事件驱动 / 角色团队 / handoff / 单循环 / 可视化。
2. **依赖与体积**：运行时依赖重量（极简 / 中等 / 重）。
3. **多模型支持**：是否模型无关（自研适配器 vs 仅绑一家）。
4. **工具 / MCP**：原生 function calling、MCP 接入成熟度。
5. **状态持久化**：Checkpoint / 对话历史 / 需自接。
6. **人机协作（HITL）**：审批挂起、恢复机制。
7. **可观测性**：内置 tracing / 需自备。
8. **自愈 / 容错**：重试、纠错、死循环防护。
9. **类型安全**：Pydantic / 类型 State / 弱类型。
10. **部署形态**：SDK-only / 自带服务 / 云平台 / 托管。
11. **学习曲线**：上手指时间 / 心智负担。
12. **生态与成熟度**：star、企业案例、多语言。

---

## 3. 横向对比总表

> 单元格精简，详见 §5 分评论。✔=原生一等 / △=部分/需自接 / ✗=缺失/弱。

| 维度 | **SynapseAgent** | LangGraph | AutoGen v0.4 / MAF | CrewAI | OpenAI Agents SDK | Pydantic AI | Smolagents | Dify | Coze |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 范式 | 状态-突触图 | 有向图状态机 | 事件驱动 actor | 角色团队 crew | handoff 交接 | 单 agent 循环 | CodeAgent 单循环 | 可视化工作流 | 可视化 Bot |
| 依赖体积 | **极简**（pydantic+mcp） | 重（LangChain 抽象层） | 中 | 中 | 轻 | 轻 | **极简**（<1000 LOC） | 平台（Docker） | 云平台 |
| 多模型 | △仅 DeepSeek 内置 | ✔模型无关 | ✔模型无关 | ✔模型无关 | △OpenAI 优先 | ✔模型无关 | ✔（LiteLLM） | ✔100+ 模型 | △豆包优先 |
| 工具/MCP | ✔原生 FC + MCP 实测 | ✔1.0 一等 MCP | △经 MAF/社区 | ✔原生 v1.10+A2A | ✔原生 MCP | ✔一等 MCP | △MCPClient（resources 待补 #1460） | △平台集成 | △插件市场 |
| 持久化 | ✔内存/SQLite/Redis | ✔checkpointer（PG/SQL/Redis） | ✔Cosmos/Postgres | △Flows 新增 | △需自接 | △需自接 | ✗生产需自加 | ✔平台内置 | ✔平台内置 |
| HITL | ✔HumanApprovalNode+resume | ✔interrupt | △需自搭 | △较弱 | △guardrails | △需自搭 | ✗ | △平台节点 | △平台节点 |
| 可观测性 | ✔GraphTracer+OTLP | ✔LangSmith（最成熟） | ✔OTel 一等 | △OTel 自备 | ✔内置 tracing | ✔Logfire | △自备 | ✔平台面板 | ✔平台面板 |
| 自愈/容错 | ✔CoT+JSONFixer+重试+Router 纠错 | △图+重试 | △团队终止条件 | △有限 | △guardrails | △自备 | △自备 | △平台 | △平台 |
| 类型安全 | ✔Pydantic State | ✔typed state | ✔typed msg | △轻 | **✔最强**（RunContext） | **✔最强** | △轻 | △可视化弱类型 | △可视化弱类型 |
| 部署形态 | △自带 Web 服务（dev） | ✔LangGraph Cloud | △SDK/自托管 | △SDK+可选 AMP | △SDK | △SDK | △SDK | ✔私有化/云 | ✔云 SAAS |
| 学习曲线 | 中（图心智） | 中-高（图心智+抽象） | 中-高（actor） | **低**（角色直觉） | **低**（handoff） | 中（类型） | **低**（千行可读） | **低**（拖拽） | **低**（零代码） |
| 生态/成熟度 | ✗（新、无案例） | **✔最强**（Klarna/Uber/LinkedIn） | △（AG2 fork 分裂） | **✔52k★/20亿执行** | ✔OpenAI 背书 | △成长中 | △AWS 案例 | ✔国内开源强 | ✔字节生态 |

---

## 4. 分框架简评

### 5.1 LangGraph（LangChain）
- **定位**：有向图状态机，agent=节点、transition=边，状态流经图并持久化。2026 仍是「控制力最强、大厂承认度最高」的稳妥牌。
- **强项**：checkpointer 持久化（PG/SQLite/Redis）久经验证；LangSmith 可观测最成熟；Klarna(85M 用户)/LinkedIn/Uber/Replit 等已验证生产案例；LangGraph 1.0 起一等 MCP；langgraph.js v1.1.4 稳定（TS 端口）。
- **弱项**：抽象层叠抽象层，社区对「过度抽象 + API churn」有反弹；文档散、版本易混；LangGraph Cloud 大规模计费会超预期；重。
- **与 SynapseAgent**：**最直接竞品**。SynapseAgent 的图范式 + 极简依赖是正面对标 LangGraph 重抽象的差异化切入点。

### 5.2 AutoGen v0.4 / Microsoft Agent Framework（MAF）
- **定位**：事件驱动 actor 模型（0.2→0.4 完全重写）。2026-04-03 **Microsoft Agent Framework 1.0 GA**，合并 AutoGen + Semantic Kernel，统一 .NET + Python SDK，支持 MCP + A2A。
- **强项**：async 事件驱动、可分布式（gRPC + Cosmos/Postgres 后端）、OTel 一等、typed message 契约、AG2 之外的微软背书。
- **弱项**：0.2→0.4 重写制造文档废墟；原团队 fork 出 **AG2**（社区版，MIT），生态分裂；对话模式易无限循环、token 消耗高（同任务可达 LangGraph 的 5–6×）；微软投资正转向 Semantic Kernel / MAF。
- **与 SynapseAgent**：事件驱动 + 强可观测 + 分布式是 SynapseAgent 当前缺失的维度（SynapseAgent 是单机纯异步图，无分布式 runtime）。

### 5.3 CrewAI
- **定位**：角色/团队隐喻（researcher→writer→reviewer），上手最快。
- **强项**：~10 分钟出原型（CLI scaffolder）；角色抽象直觉；内置短/长/实体记忆；MCP + A2A 一等；**52.4k★、约 20 亿次执行/年**；社区活跃。
- **弱项**：细粒度控制难（条件分支/循环/动态 spawn 弱于 LangGraph）；debug 不透明（无 LangSmith 级）；云定价激进（$6K→$60K/年）；YAML 配置有云锁定。
- **与 SynapseAgent**：易用性竞品。SynapseAgent 的「子 Agent researcher/coder + workers_mgr」概念与之相似，但 CrewAI 的上手速度与社区远胜。

### 5.4 OpenAI Agents SDK
- **定位**：轻量 SDK，handoff 交接多 agent，zero-to-agent < 1 小时。
- **强项**：内置 tracing / guardrails / session 持久化；`@openai/agents` JS 端口（v0.8.3，滞后 Python）；OpenAI 生态广。
- **弱项**：**OpenAI 模型优先**（其他模型集成深度弱）；stateful 长程工作流弱（handoff 默认无状态）；语义记忆层薄。
- **与 SynapseAgent**：轻量路线参照。SynapseAgent 的「工具按需加载 + 慢工具禁用 + MCP 超时下线」等工程细节比它扎实，但缺它的内置 tracing 开箱体验。

### 5.5 Pydantic AI
- **定位**：类型安全优先的单 agent 循环，tools/deps/outputs 全 Pydantic 校验。
- **强项**：**类型安全最强**（RunContext[Deps] 注入、结构化输出校验把模型漂移变异常）；Logfire 可观测好；模型无关。
- **弱项**：无原生多 agent（靠 handoff 思路自搭）；持久化需自接；社区较新。
- **与 SynapseAgent**：类型安全维度 SynapseAgent 用 Pydantic State 已接近，但缺「输出结构化校验 + 依赖注入」式 API（可借鉴放大）。

### 5.6 Smolagents（HuggingFace）
- **定位**：CodeAgent，<1000 行可读，最快概念验证。
- **强项**：极简、审计友好；MCP tools 支持（MCPClient）；多模型（LiteLLM）；AWS 医疗案例。
- **弱项**：**无 checkpoint**（生产多租户需自加）；MCP resources 仍 pending（issue #1460）；Python only。
- **与 SynapseAgent**：极简路线参照。SynapseAgent 依赖同样极简，但多了图/持久化/自愈，体积仍可控。

### 5.7 Dify（国内·开源平台）
- **定位**：可视化拖拽 LLM 应用平台，Agent+工作流+RAG 一体，开源可私有化。
- **强项**：非技术友好；RAG/模型网关/API 服务开箱；100+ 模型；**国内模型（Qwen/GLM/DeepSeek）集成好**；全量私有化；中文生态强。
- **弱项**：复杂逻辑表达弱于代码；平台层延迟；Agent 能力弱于专用框架；迁移绑定风险。
- **与 SynapseAgent**：不同赛道（平台 vs 框架）。但 Dify 的「私有化 + 国内模型 + 工作流可视化」是 SynapseAgent 若想做「产品化」该借鉴的。

### 5.8 Coze / 扣子（国内·云平台）
- **定位**：零代码 Bot 构建，字节生态。
- **强项**：1 小时出 Bot；一键发布抖音/飞书/微信；插件市场丰富；中文体验好。
- **弱项**：数据上云；逻辑严谨分支弱（不如 Dify 工作流确定）；平台规则约束。
- **与 SynapseAgent**：纯平台赛道，不作为框架竞品对标。

---

## 5. SynapseAgent 定位：差异化与差距

### 5.1 差异化强项（护城河）
- **极简依赖 + 纯异步**：仅 `pydantic + mcp`，LLM HTTP 走标准库 urllib（零 SDK）。对比 LangGraph 的「重」、AutoGen 的「重写废墟」，这是真实工程优势。
- **状态-突触图 + 四层解耦**：零业务逻辑的图内核（Node/Router/Edge/Hooks/Compressor），层间只过 State 与接口——可独立复用，对标 LangGraph 控制力但不背抽象债。
- **自愈闭环内置**：CoT 思考流隔离 + JSONFixer 格式修复 + 节点指数退避重试 + Router 条件纠错跳转——**多数框架靠图/重试，少有内置 Fixer 节点**，这是独到点。
- **工程化细节扎实**：原生 function calling（无文本 JSON 解析）、工具按需加载 + `enable_tool_group` 元工具动态发现、慢工具默认禁用、MCP 20s 超时 + 连续 2 次故障自动下线、历史滑窗保证 tool 配对不被拆散——这些「防会话卡死」的细节是对标里少见的。
- **安全内置**：HITL（HumanApprovalNode + InterruptSignal + resume）、输入通道分离 `<untrusted_data>`、一键终止、异常序列检测——对齐企业级要求。
- **可观测自洽**：GraphTracer + OTLP/HTTP 导出（无 LangSmith 绑定），并发安全按 (thread_id, node) 隔离。
- **自带 Web 控制台**：SSE 流式 / 审批 / 轨迹 / 工具管理，key 仅存服务端，代理不可达降级本地关键词池——开箱可用。

### 5.2 当前差距 / 风险
- **生态与案例**：新项目、无公开 star / 企业案例，远弱于 LangGraph / CrewAI。README 称 136 用例，但**未验证跑通**（本机仅装了 pytest，未执行）。
- **多模型仅 DeepSeek 内置**：`LLMRouter` 设计支持扩展，但缺 OpenAI / Claude / GLM / Qwen 现成适配器。对比 Pydantic AI / LangGraph 的模型无关，易被贴上「DeepSeek 专用」标签。
- **生产部署故事缺失**：当前是 `python -m app.server` 的 dev 级 Web，无 Dockerfile / 进程守护 / 多租户 / 鉴权体系（你的 Equality-Agent 已有 pbkdf2+hmac 鉴权、多用户桶，可借鉴）。
- **分布式 / 多租户**：无（AutoGen v0.4 / LangGraph 已有）。长期看限制规模化。
- **前端非生产级**：手写 HTML/JS 三分离，无框架，够用但非体系化 UI。
- **多语言**：纯 Python（LangGraph / OpenAI 有 JS 端口；MAF 有 .NET）。

### 5.3 竞品 2026 已发生的动态（窗口收窄警告）
- Microsoft Agent Framework 1.0（2026-04-03）合并 AutoGen+Semantic Kernel，.NET+Python，MCP+A2A。
- LangGraph 1.0 一等 MCP；Claude Agent SDK 最深 MCP 集成（200+ server 单行配置）。
- OpenAI Agents SDK 内置 tracing/guardrails/session，轻量开箱。
- CrewAI 52k★ / 约 20 亿执行，MCP/A2A 一等。
- **含义**：SynapseAgent 的「MCP 原生 / 内置可观测 / 轻量」卖点正被竞品快速追平，必须靠「极简依赖 + 自愈闭环 + 四层解耦 + 工程细节」的**组合差异**守住，并立刻补生态短板。

---

## 6. 后续开发建议（对标补齐，按优先级）

### P0 — 护住差异化、补致命短板（不补则永远 demo）
1. **多模型适配器补全**：在 `LLMRouter` 上落地 OpenAI / Claude / GLM / Qwen 适配器（`BaseLLMAdapter` 接口已就位），解除「仅 DeepSeek」印象。优先级最高。
2. **测试套件真正跑通 + CI**：执行 README 宣称的 136 用例，修复后加 GitHub Actions；对外可信度从此而来。
3. **生产部署故事**：补 `Dockerfile` + 进程守护（systemd/supervisor 或 uvicorn/gunicorn 封装），把 dev server 升级为可部署服务，对标「一键部署」。

### P1 — 放大差异化
4. **类型安全强化**：在 Pydantic State 基础上加「结构化输出校验 + RunContext 式依赖注入」（对标 Pydantic AI），让工具输出漂移变可捕获异常。
5. **可观测性可视化**：GraphTracer + OTLP 已有，前端补一个 Trace 面板（消费 `/api/trace` / `SA_TRACE_ECHO`），让「节点级耗时 + token 累计」可视。
6. **子 Agent 端到端示例 + 评估**：researcher/coder + workers_mgr 已就绪，补「主 Agent 委派→子 Agent 执行→结果回收」完整 demo 与 `eval/` 评分，坐实多智能体能力。

### P2 — 生态与互通
7. **HTTP API 优先 / 可选 TS 端口**：让前端与其他语言可调，脱开纯 Python 绑定。
8. **与 Equality-Agent 能力互通**：复用其 pbkdf2+hmac 鉴权、多用户桶、SQLite 长期记忆 + RAG（ChromaDB/bge-m3）成果，给 SynapseAgent 补企业级多用户与长期记忆。
9. **文档**：生产部署指南、迁移指南、架构图（可用 Visualizer 出 SVG），降低上手门槛。

---

## 7. 参考来源（2026-08 联网核对）

- JetBrains PyCharm Blog / Firecrawl / Alice Labs — *Best Agentic Frameworks 2026*（选型指南）
- digitalapplied.com — *Five Agent Frameworks, one Decision Matrix*（18 维对比矩阵）
- AWS Builder Center — *Picking an AI Agent Framework in 2026*（含 Strands / ADK 视角）
- agentswarms.fyi — *Agentic AI Frameworks: A 2026 Comparison Guide*（持久化/成本/成功率基准）
- morphllm.com — *AI Agent Frameworks (2026 Update): 8 SDKs Compared*（2026 发布事实：MAF 1.0 GA 2026-04-03、CrewAI 52.4k★、Claude Agent SDK）
- microsoft.com/autogen — AutoGen v0.4 官方说明（事件驱动 actor 架构）
- scaled2c.com — *AutoGen 0.4 multiagent framework: production guide*（Runtime / Typed Messages / State Persistence）
- toolhalla.ai / openclaw-ai.net — CrewAI vs AutoGen vs LangChain 2026 评测
- sohu.com / ima.qq.com — 2026 国产 Agent 平台横评（Dify / Coze / FastGPT / RAGFlow / Coze Studio）
- 项目内 `README.md` — SynapseAgent 自身架构与能力定义

---

*报告由 WorkBuddy（平）生成，作为 SynapseAgent 继续开发的对标输入。下一步请就 §6 的 P0/P1/P2 优先级拍板，再进入具体实现。*
