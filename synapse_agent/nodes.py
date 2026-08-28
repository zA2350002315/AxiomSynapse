"""SynapseAgent · 功能节点层（可插拔）：ContextCompressor / CoTProcessor / JSONFixerNode / HumanApprovalNode。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
)

from pydantic import BaseModel, Field

from .core import InterruptSignal, SynapseState
class ContextCompressor:
    """可调用的上下文裁剪器：``await compressor(state)`` 返回裁剪后的 state。

    保留 System 消息 + 最近 max_turns 轮对话（1 轮 = 1 user + 1 assistant），
    其余消息按时间顺序归档到 ``scratchpad[archive_key]``。
    """

    def __init__(
        self,
        max_turns: int = 10,
        *,
        system_roles: Sequence[str] = ("system", "developer"),
        archive_key: str = "archived_messages",
        keep_system: bool = True,
    ) -> None:
        if max_turns < 0:
            raise ValueError("max_turns must be >= 0")
        self.max_turns = max_turns
        self.system_roles = tuple(system_roles)
        self.archive_key = archive_key
        self.keep_system = keep_system

    async def __call__(self, state: SynapseState) -> SynapseState:
        return await self.compress(state)

    async def compress(self, state: SynapseState) -> SynapseState:
        messages: List[dict] = list(state.messages)
        system = [m for m in messages if m.get("role") in self.system_roles] if self.keep_system else []
        rest = [m for m in messages if m.get("role") not in self.system_roles]
        window = self.max_turns * 2
        keep = rest[-window:] if window > 0 else []
        archived = rest[: len(rest) - len(keep)]
        state.messages = system + keep
        if archived:
            prev = state.scratchpad.get(self.archive_key, [])
            state.scratchpad[self.archive_key] = (list(prev) if isinstance(prev, list) else []) + archived
        return state


class CoTProcessor:
    """思考流隔离器：剥离 LLM 输出中的 ``<thought>...</thought>``，写入
    ``scratchpad['thinking_logs']``，保持主 messages 干净。

    可单独调用 ``extract(text)``，也可作为节点直接 ``await processor(state)``
    （处理 messages 中最后一条 assistant 消息）。
    """

    THOUGHT_RE = re.compile(r"<thought>(.*?)</thought>", re.DOTALL)

    def __init__(self, thinking_key: str = "thinking_logs") -> None:
        self.thinking_key = thinking_key

    def extract(self, text: str) -> tuple[str, List[str]]:
        """返回 (剔除思考后的文本, 思考列表)。"""
        thoughts = [m.group(1).strip() for m in self.THOUGHT_RE.finditer(text)]
        cleaned = self.THOUGHT_RE.sub("", text).strip()
        if not cleaned and thoughts:  # 防止内容丢失：全被剥离时保留占位
            cleaned = "(思考已归档)"
        return cleaned, thoughts

    async def __call__(self, state: SynapseState) -> SynapseState:
        if not state.messages:
            return state
        last = state.messages[-1]
        if last.get("role") != "assistant" or not isinstance(last.get("content"), str):
            return state
        cleaned, thoughts = self.extract(last["content"])
        if thoughts:
            logs = state.scratchpad.setdefault(self.thinking_key, [])
            logs.extend(thoughts)
        last["content"] = cleaned
        return state


class JSONFixerNode:
    """格式修复节点：接收结构化解析/校验异常，构建带错误信息的修复 Prompt
    追加到 messages，并触发重试路由（由外层 Router 决定跳回 LLM 节点）。

    错误来源约定：``scratchpad['parse_error']``（JSON 语法/未知工具）或
    ``scratchpad['tool_error']``（工具参数校验/执行异常）。
    """

    def __init__(
        self,
        max_fixes: int = 2,
        *,
        error_key: str = "last_error",
        attempts_key: str = "fix_attempts",
    ) -> None:
        self.max_fixes = max_fixes
        self.error_key = error_key
        self.attempts_key = attempts_key

    @staticmethod
    def build_fix_prompt(error: str, tool_schema: Optional[Dict[str, Any]] = None) -> str:
        prompt = (
            "你上一次的输出存在问题，请修正后重新输出。\n"
            f"错误信息：{error}\n"
            "要求：如果还需要调用工具，只输出一个合法的 JSON 对象，格式为 "
            '{"action": "<工具名>", "args": {<参数名>: <值>}}，参数必须符合工具 Schema；'
            "如果已获得足够信息，直接用纯文本给出最终回答，不要输出任何 JSON。"
        )
        if tool_schema:
            prompt += f"\n工具 Schema 参考：{json.dumps(tool_schema, ensure_ascii=False)}"
        return prompt

    async def __call__(self, state: SynapseState) -> SynapseState:
        # 新错误优先；无新错误时回退到上次归档的错误（保证连续调用可计数到超限）
        error = state.scratchpad.get("parse_error") or state.scratchpad.get("tool_error")
        if error is None:
            error = state.scratchpad.get(self.error_key)
        if error is None:
            return state
        attempts = state.scratchpad.get(self.attempts_key, 0)
        if attempts >= self.max_fixes:
            state.error = f"JSONFixerNode: 修复超过 {self.max_fixes} 次仍未成功: {error}"
            return state
        attempts += 1
        state.scratchpad[self.attempts_key] = attempts
        state.scratchpad[self.error_key] = error
        state.messages.append(
            {"role": "user", "content": self.build_fix_prompt(error)}
        )
        # 清除错误标记，让路由回到 LLM 节点重试
        state.scratchpad.pop("parse_error", None)
        state.scratchpad.pop("tool_error", None)
        return state


class HumanApprovalNode:
    """人类审批挂起节点（HITL）：首次进入抛 InterruptSignal 挂起；
    收到 ``scratchpad['human_decision']`` 后消费决策并放行。

    典型路由::

        @app.router("llm_node")
        async def route(state):
            if state.scratchpad.get("tool_call", {}).get("action") in SENSITIVE_TOOLS:
                return "approval_node"     # 敏感工具 → 先审批
            return "tool_node"

        app.add_node("approval_node", HumanApprovalNode(task="tool_approval"))

    决策约定（由 ``app.resume(decision=..., note=...)`` 写入）：
    - ``action == "approve"``：放行，修正意见存入 ``scratchpad['approval_note']``；
    - ``action == "reject"``：拒绝执行，置 ``state.error`` 由路由接管；
    - 其他 action 视为带修正意见的放行（note 原样保留）。
    """

    def __init__(self, *, task: str = "tool_approval", decision_key: str = "human_decision") -> None:
        self.task = task
        self.decision_key = decision_key

    async def __call__(self, state: SynapseState) -> SynapseState:
        decision = state.scratchpad.get(self.decision_key)
        if decision is None:
            # 首次进入：请求审批并挂起
            raise InterruptSignal(
                task=self.task,
                payload={
                    "tool_call": state.scratchpad.get("tool_call"),
                    "last_user_msg": state.messages[-1].get("content", "")[:200] if state.messages else "",
                },
                thread_id=state.thread_id,
            )
        state.scratchpad.pop(self.decision_key, None)
        if decision.get("action") == "reject":
            state.error = f"Human rejected ({self.task}): {decision.get('note') or '未提供原因'}"
        else:
            state.scratchpad["approval_note"] = decision.get("note")
        return state


# ============================================================================
# 第 4 层：持久化适配器（Persistence）
# ============================================================================


