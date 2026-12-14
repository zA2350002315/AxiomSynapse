"""AxiomSynapse · scratchpad 契约键唯一来源（跨文件共享常量）。"""
from typing import Final

INTERRUPT_KEY: Final[str] = "_interrupt"
HUMAN_DECISION_KEY: Final[str] = "human_decision"
APPROVAL_NOTE_KEY: Final[str] = "approval_note"

TOOL_CALL_KEY: Final[str] = "tool_call"
LAST_TOOL_CALL_KEY: Final[str] = "last_tool_call"
TOOL_ERROR_KEY: Final[str] = "tool_error"

PARSE_ERROR_KEY: Final[str] = "parse_error"
LAST_ERROR_KEY: Final[str] = "last_error"
FIX_ATTEMPTS_KEY: Final[str] = "fix_attempts"

ARCHIVED_MESSAGES_KEY: Final[str] = "archived_messages"
THINKING_LOGS_KEY: Final[str] = "thinking_logs"

LAST_USAGE_KEY: Final[str] = "last_usage"
LAST_MODEL_KEY: Final[str] = "_last_model"
NODE_DETAIL_KEY: Final[str] = "_node_detail"
LAST_INPUT_KEY: Final[str] = "last_input"
LAST_OUTPUT_KEY: Final[str] = "last_output"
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
