# StateSynapse · HR 视角作品集文案（最终版）

> 适用：HR 筛选简历 / 招聘平台项目描述 / 作品集主页项目卡
> 写作时间：2026-08-28

---

**Learnable Synapse Graph**——一个图结构永远静态、学习全部发生在数据层（边权重 / 决策信用 / 路径指纹）的 LLM Agent 框架。

**StateSynapse**（独立设计并实现，2026）

**核心创新**：提出 *Learnable Synapse Graph* 范式——图结构永远静态、图"知道的东西"（边权重 / 决策信用 / 路径指纹）通过失败归因和成功强化在线学习。实现了三层闭环：M1 边会挑路（滞回 + 冷却防振荡）、M2 高频路径自动压缩成捷径、M3 记忆图参与路由。三层都是数据层学习，图代码零改动，可回退、可 A/B。

**工程化深度**：

- 自研四层解耦核心引擎（2,659 行，零第三方 LLM SDK，依赖仅 `pydantic + mcp`）
- 5 类错误归因（unknown_tool / tool_strategy_error / confirm_no_execute / premature_stop / unfinished）+ 惩罚力度分级（8/8/5/3/3），替代行业常见的固定 5 次降权
- 写承诺门（确定性写校验）、输入通道分离（`<untrusted_data>` 注入防护）、HITL 审批挂起 / 恢复
- A2A 1.0.1 协议全量实现：AgentCard、8 状态 Task 状态机、SSE 流式、JSON-RPC 2.0 错误码
- 105+ 真实 MCP 工具，264+ 测试用例

**评估证据**：

- 20 任务 eval 95% 成功率、BFCL 87.5% 工具调用成功率、N-run 一致率 90%
- τ-bench 反常识发现：planning 模块在多轮对话中为负资产（engine+planner 18.2% vs engine-planner 32.0%），推动场景自适应 System 1/2 设计

**技术栈**：Python 3.11+ / asyncio / Pydantic v2 / MCP stdio / 标准库 urllib（零 LLM SDK）/ SQLite / FastMCP

---

**诚实标注**

- 评估集规模小（20 任务，不与 SWE-bench 等工业基准对标）
- 无第三方复现（公网搜不到这个项目，所有数字都是自报）
- 生产化程度有限（本地单实例，未做分布式 / 监控 / 限流）
- 学习闭环未充分验证（M1+M2+M3 已实现，但 N-run 收敛数据尚缺）

---

*最终版 · 2026-08-28*
