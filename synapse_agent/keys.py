"""AxiomSynapse · scratchpad 契约键唯一来源（跨文件共享常量）。

为什么存在：``'tool_call'`` / ``'_interrupt'`` / ``'last_usage'`` 这类键散落在
core / nodes / tracer / app 多层之间，靠注释约定。拼错 key 零报错、静默失效
（读侧拿到 None，写侧写进无人消费的死键）——这是跨文件隐式契约里最贵的一类 bug。

规则：
- **读写 scratchpad 一律引用本模块常量**，禁止在业务代码里新写裸字符串键。
- 本模块零依赖（不 import core / nodes），任何一层都可安全引用。
- 各节点类若已把键参数化（如 ``error_key=`` / ``archive_key=``），参数默认值也
  应指向这里的常量——同一键只有一处定义，可 grep、可重构、可改名。
"""
from typing import Final

# ---- 图调度 / HITL（core ↔ nodes ↔ app）----
#: HITL 挂起标记：core.run 捕获 InterruptSignal 后写入（含恢复点），resume 消费后弹出
INTERRUPT_KEY: Final[str] = "_interrupt"
#: 人类审批回执：resume(decision=...) 写入，HumanApprovalNode 消费后弹出
HUMAN_DECISION_KEY: Final[str] = "human_decision"
#: 人类修正意见：HumanApprovalNode 放行时写入，工具节点/引擎据此覆盖参数
APPROVAL_NOTE_KEY: Final[str] = "approval_note"

# ---- 工具调用链（nodes ↔ app ↔ tracer）----
#: 当前工具调用快照：{action/name, args}，路由/审批节点据此决策
TOOL_CALL_KEY: Final[str] = "tool_call"
#: 工具执行结果快照：{name, args, ok, result/error}，tracer 消费后做 emit-once
LAST_TOOL_CALL_KEY: Final[str] = "last_tool_call"
#: 最近一次工具调用失败详情（执行异常原文）
TOOL_ERROR_KEY: Final[str] = "tool_error"

# ---- 修复 / 重试（nodes）----
#: 结构化解析失败详情（JSON 语法 / 未知工具）
PARSE_ERROR_KEY: Final[str] = "parse_error"
#: JSONFixer 最近一次归档的错误（无新错误时回退读取）
LAST_ERROR_KEY: Final[str] = "last_error"
#: JSONFixer 已尝试修复次数
FIX_ATTEMPTS_KEY: Final[str] = "fix_attempts"

# ---- 上下文 / 记忆（nodes ↔ app）----
#: ContextCompressor 归档的旧消息（按时间顺序追加）
ARCHIVED_MESSAGES_KEY: Final[str] = "archived_messages"
#: CoTProcessor 剥离出的思考流
THINKING_LOGS_KEY: Final[str] = "thinking_logs"

# ---- 观测（tracer ↔ app）----
#: LLM 节点写入的 token 用量（LLMResult.usage），tracer 累计
LAST_USAGE_KEY: Final[str] = "last_usage"
#: LLM 节点本轮实际使用的模型 id（供前端按真实用量计费）
LAST_MODEL_KEY: Final[str] = "_last_model"
#: 节点结构化产出快照（planner 计划等，供前端展示）
NODE_DETAIL_KEY: Final[str] = "_node_detail"
#: LLM 决策输入预览 / 输出摘要（节点详情抽屉）
LAST_INPUT_KEY: Final[str] = "last_input"
LAST_OUTPUT_KEY: Final[str] = "last_output"
#: 机制层异常计数累积（工具参数解析失败 / 拒绝检测等），tracer 只读计数
ENGINE_WARNS_KEY: Final[str] = "_engine_warns"


__all__ = [
    "INTERRUPT_KEY",
    "HUMAN_DECISION_KEY",
    "APPROVAL_NOTE_KEY",
    "TOOL_CALL_KEY",
    "LAST_TOOL_CALL_KEY",
    "TOOL_ERROR_KEY",
    "PARSE_ERROR_KEY",
    "LAST_ERROR_KEY",
    "FIX_ATTEMPTS_KEY",
    "ARCHIVED_MESSAGES_KEY",
    "THINKING_LOGS_KEY",
    "LAST_USAGE_KEY",
    "LAST_MODEL_KEY",
    "NODE_DETAIL_KEY",
    "LAST_INPUT_KEY",
    "LAST_OUTPUT_KEY",
    "ENGINE_WARNS_KEY",
]
