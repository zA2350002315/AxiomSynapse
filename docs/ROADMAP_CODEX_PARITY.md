# SynapseAgent → Codex 标准对标路线图(2026-08-28)

> 依据:2026-08-28 全盘代码扫描 + 缓存命中率量化分析 + 与 Codex/Claude Code 实际使用差距。
> 原则:**核心自研不动,标准件引入(commodity 层),按杠杆/成本比排序,逐项推进。**

## 〇、"Codex 标准"的诚实拆解

Codex 的体验 = **模型能力(上限) × harness 工程(下限) × 工程协作面(效率)**。
- 模型:GPT-5 级。deepseek-v4-flash/minimax-free 工具选择弱是模型层差距,prompt/工程最多补 20-30%,补不满。LiteLLM 已就位,切强模型是开关不是工程。
- harness:这正是自研引擎的主场,当前真实水平 = **对话内可靠性已接近,工程协作面缺位**。
- 结论:追平 Codex ≠ 造 Codex,而是把下限(harness+工程基座)提到它的水准,上限靠换模型随时解锁。

## 一、六维度差距与目标

| 维度 | 现状 | Codex 水准 | 目标(可衡量) |
|------|------|-----------|--------------|
| 1. 工程基座 | **无 git**、CI 空转、print+吞异常 100+ 处 | 全程版本化、可回滚 | git 全程版本化;关键路径 logger;pytest 全绿 |
| 2. 上下文/成本 | schema 47k 字符占 input 60-75%;首轮命中 ~21% | 工具 15-20 个,90%+ 命中 | 默认核心组 ≤30 工具;多轮命中率 ≥85%;单任务 input 成本 -50% |
| 3. 工具可靠性 | 工具选择弱(模型层);eval 三套并存、基线不入库 | 工具调用极准,回归有基线 | eval 收敛为一套,golden set 成功率入库,每次改动跑回归 |
| 4. 计划与控制权 | planner 自动跑,无用户可见的计划审批 | plan mode:先出计划→批准→执行 | plan 模式:planner 产出 → 前端展示 → /api/resume 批准后执行 |
| 5. 安全沙箱 | code_exec 有 AST 沙箱;powershell 无 OS 级隔离 | 沙箱执行模式,文件/网络白名单 | powershell 高危命令默认拒;沙箱逃逸面收窄 |
| 6. 学习闭环(差异化) | 突触 M1-M3/自蒸馏全默认关,灰度未收口 | (Codex 无此层,我们的增量优势) | A/B 数据说话后逐项默认开 |

## 二、分阶段执行清单

### Phase 1 — 止血 + 最大杠杆(1-2 天)
1. **git init + .gitignore + 首次提交**(消除最高风险;CI 自动激活)
2. **默认工具组收敛**:106 → 核心 ~25(filesystem 8 / code_exec / powershell / tavily / context7 / task 五件套 / 记忆技能系 / read_tool_output / delete_file / parallel_delegate / session_info);browser/github/weather/sequentialthinking/a2a 挪按需组。预期:input 16k→7k,命中率翻倍,input 费用 -50%
3. **修 agent_worker.py:157 `_build_tools` 签名 bug** + 补子代理测试
4. **eval 基线入库**:三套评估收敛为 run_eval(HTTP 模式)一套,golden set 结果写 `eval/baseline.json`,改动后必跑

### Phase 2 — harness 对齐(3-5 天)
5. **plan mode**:planner 产出计划 → 前端卡片展示 → 批准/修改后继续(复用 HITL 通道)
6. **schema 瘦身**:MCP 工具 description 截断 + parameters 去冗余(wire 上 447 字符/工具 → 目标 ~250)
7. **logger 替换**:graph_runtime/agent_engine 先行,print→logging,吞异常处至少 log.warning
8. **沙箱加固**:powershell 高危命令黑名单默认拒(format/del /s /rd/注册表/计划任务);可行则 Job Object 隔离
9. **压缩写回堵点**(遗留):`maybe_compress_budget` 修复写回 state.messages,消掉尾部恒 13% 的命中损失

### Phase 3 — 上限与差异化(持续)
10. **突触灰度收口**:M1 衰减默认开(纯读无损)→ M3 建链观察 → M2 纠错按数据;决策点全走 A/B 数据
11. **技能自蒸馏**:开启后跑一周,评估误蒸馏率
12. **模型升级实验**:同一 golden set 上跑 deepseek-v4-flash vs 一个强模型(用户选),量化"harness 相同、模型不同"的差距,给换模型决策提供数据
13. **工程协作面**(可选,向 Codex 靠):会话导出/回放、.synapse/settings.json 细粒度权限文件

## 三、验收标准

- [ ] `pytest` 全绿(现 7 failed)
- [ ] 多轮会话缓存命中率 ≥85%(现首轮 21%,多轮 60-85%)
- [ ] golden set 成功率 ≥ 基线 +10%,且每次改动可回归
- [ ] 单任务 input 成本较 2026-08-28 基线 -50%
- [ ] plan mode 全流程可用
- [ ] 所有改动有 git 历史可回滚
