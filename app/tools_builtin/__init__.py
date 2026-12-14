"""tools_builtin.py — 主 Agent 内建工具实现与机制辅助函数（从 agent_engine.py 解耦）。

只包含模块级函数（task_*/skill_*/http_*/db_*/code_exec/powershell/delete_file/
parallel_delegate 等）与机制层辅助（写承诺门/拒绝检测/幻觉提醒判定），
无 ToolAgent 状态依赖。ToolAgent 通过 `from app.tools_builtin import (...)` 重新导入以保兼容。

提示词常量与构建器已抽离至 ``app/prompts.py``（P1.4 解耦），此处 re-export 保兼容。
"""
from __future__ import annotations

from .skills import list_skills, find_skill, load_skill, read_skill_file, run_skill_script
from .http import _http_request, http_get, http_post, _HTTP_MAX_BYTES
from .web import web_fetch, web_search, tavily_search
from .code import (
    grep, glob, grep_code, read_file_lines, edit_file, glob_files,
    delete_file, write_file, move_file, create_directory, read_file,
)
from .shell import shell
from .subagent import make_subagent_tool, subagent_needs_approval
from .exec import code_exec, estimate_tokens, powershell
from .kernel import program_inspect, program_call
from .db import db_query, db_execute
from .extras import (
    session_info, _offload_tool_output, read_tool_output,
    _strip_tag_prefix, _tag_of, memory_tidy,
    image_gen, list_image_backends,
    _TAG_PREFIX_RE,
)

import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from app.services import skills_lib
from app.services.structured import ToolContext
from app.services.state_schema import sp
from pydantic import BaseModel, Field
from app.services.write_ops import (
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)
from app.models.prompts import (  # noqa: F401
    HALLUCINATION_NUDGE,
    HALLUCINATION_NUDGE_HARD,
    REFUSAL_NUDGE,
    SYSTEM_PROMPT,
    build_system_prompt,
)

_SPECIFIC_UNIT = re.compile(
    r"\d[\d,.\s]*(GB|MB|KB|TB|G\b|M\b|°C|℃|端口|进程|服务|版本|token|毫秒)"
    r"|(端口|进程|服务)\s*\d+",
    re.I)
_PATH_PAT = re.compile(r"[A-Za-z]:[\\/][\w\\/.\- ]+|/(?:[\w\-]+/)+[\w\-]+")

def _asserts_specifics(reply: str) -> bool:
    """回复是否断言了具体数值/路径（状态类断言信号，非常识数字）。"""
    t = (reply or "")
    return bool(_SPECIFIC_UNIT.search(t) or _PATH_PAT.search(t))

_CITE_NUM = re.compile(r"(?<![A-Za-z0-9])-?\d[\d,]*(?:\.\d+)?%?")
_CITE_URL = re.compile(r"https?://\S{6,}")
_CITE_UNIX = re.compile(r"(?:/[\w.\-]+){2,}")  # ≥2 段 Unix 路径，段内可含点（run.log）

def _extract_citable_tokens(text: str, cap: int = 60) -> List[str]:
    """从工具输出提取「应被最终回答引用」的关键 token（顺序去重，截断至 cap）。

    提取范围（刻意保守，宁漏勿误）：
    - 数值：≥2 位有效数字（排除 0-9 单字符与 exit=0 之类噪声）；
      ``263.0`` 同时产出 ``263`` 变体，避免模型写整数形式被误判未引用；
    - 路径（Windows/Unix）、URL。

    **不提取**：纯文本词汇（"成功"/文件名等噪声大）、JSON 键名。
    消费方语义：候选回答命中**任意一个** token 即视为已引用（宽松放行防误伤，
    比如回答"约 26 万" vs 结果 260000 会被数值形态差异误伤，故只拦
    「一个都没引用」的极端空话收尾，如"好的喵~这次真的执行！"）。
    """
    t = str(text or "")
    out: List[str] = []
    seen = set()
    for m in _CITE_NUM.findall(t):
        tok = m.replace(",", "")
        if len(tok.rstrip("%.")) < 2:  # 排除 0-9 / "0%" 等单字符噪声
            continue
        if tok.lstrip("-").endswith(".0"):
            alt = tok[:-2]
            if len(alt.rstrip("%")) >= 2 and alt not in seen:
                seen.add(alt)
                out.append(alt)
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
        if len(out) >= cap:
            return out
    for pat in (_PATH_PAT, _CITE_UNIX, _CITE_URL):
        for m in pat.findall(t):
            tok = m.strip().rstrip(").,;，。；）")
            if " " in tok:
                head, rest = tok.split(" ", 1)
                if not any(c in rest for c in "\\/"):
                    tok = head.rstrip(".,;")
            if tok not in seen and len(tok) >= 5:
                seen.add(tok)
                out.append(tok)
                if any(c in tok for c in "\\/"):
                    base = tok.replace("\\", "/").rstrip("/").split("/")[-1]
                    if len(base) >= 4 and base not in seen:
                        seen.add(base)
                        out.append(base)
                if len(out) >= cap:
                    return out
    return out

_STATE_CHANGE_VERBS = (
    "取消", "退款", "退订", "修改", "更改", "改", "更新", "设置", "调整",
    "提交", "发送", "下单", "注册", "预约", "删除", "添加", "移除", "替换",
    "转账", "支付", "订购", "重置", "申请", "办理", "改地址", "改密码",
    "create", "cancel", "refund", "modify", "update", "set", "change",
    "submit", "send", "delete", "remove", "add", "replace", "transfer",
    "pay", "book", "register", "apply", "reset", "order",
)

def _has_state_change_verb(text: str) -> bool:
    """用户请求是否含状态变更动词（写操作意图信号，非对象关键词）。"""
    t = (text or "").lower()
    return any(v.lower() in t for v in _STATE_CHANGE_VERBS)

def _requires_write(state: Any, sensitive: set) -> bool:
    """写承诺门：判断本请求是否应执行写操作（requires_write）。"""
    user = _last_user_text(state)
    if _is_query_request(user):           # 查询类 → 不写
        return False
    plan = state.plan
    if isinstance(plan, list):
        for s in plan:
            if isinstance(s, dict):
                tool = str(s.get("tool", "") or "")
                if tool and _is_write_action(tool, sensitive):
                    return True
    for m in state.messages:
        if m.get("role") == "user" and _has_state_change_verb(m.get("content", "")):
            return True
    return False

_REFUSAL_PHRASES = (
    "做不到", "无法", "不能", "看不到", "没有能力", "无能为力", "做不了",
    "无法完成", "不能完成", "我不行", "没有这个功能", "不具备", "我帮不了",
    "没法", "没办法", "不能直接", "无法直接",
)

def _is_refusal(text: str) -> bool:
    """判断回复是否为『不作为式拒绝』：短句（≤400 字）+ 含拒绝短语。

    长回复（解释/方案/部分完成）不算拒绝——避免误伤真实受限场景。
    """
    t = (text or "").strip()
    if len(t) > 400:
        return False
    return any(p in t for p in _REFUSAL_PHRASES)

def _session_used_tools(state: Any) -> bool:
    """本轮会话是否已调用过工具（拒绝前有尝试 → 不纠正，避免误伤）。"""
    if getattr(state, "tool_calls_log", None):
        return True
    return any(m.get("role") == "tool" for m in getattr(state, "messages", []))

def _last_user_text(state: Any) -> str:
    """取最新一条用户消息文本（幻觉提醒判断查询类请求用）。"""
    for m in reversed(state.messages):
        if m.get("role") == "user":
            return str(m.get("content") or "")
    return ""

SUMMARY_PROMPT = (
    "你是对话摘要器。把对话片段压缩成一份中文摘要，保留：用户的核心目标、"
    "关键事实（文件路径/数字/接口/表名等）、已确认的结论、未完成事项。"
    "只输出摘要正文，不要任何前缀或解释。"
)

_TOOL_PRIORITIES = {}

def register_builtin_tools(registry: Any) -> List[str]:
    """将核心原语（source=None）、按需本地组（image/extra）与兼容别名（_legacy）注册进 registry。"""
    core_read_only = {read_file, grep, glob, web_fetch, web_search}
    for _fn in (read_file, edit_file, write_file, delete_file, move_file,
                grep, glob, shell, web_fetch, web_search):
        registry.register(
            _fn,
            priority=_TOOL_PRIORITIES.get(_fn.__name__, 0),
            read_only=True if _fn in core_read_only else False,
        )

    for _fn in (image_gen, list_image_backends):
        registry.register(_fn, source="image", read_only=(_fn is list_image_backends))
    for _fn in (http_get, http_post, db_query, db_execute, memory_tidy):
        registry.register(
            _fn,
            source="extra",
            read_only=(_fn in (http_get, db_query)),
        )

    legacy_read_only = {read_file_lines, grep_code, glob_files, read_tool_output}
    for _fn in (read_file_lines, grep_code, glob_files, powershell, code_exec,
                create_directory, read_tool_output):
        registry.register(
            _fn,
            source="_legacy",
            read_only=True if _fn in legacy_read_only else False,
        )
    return [s.name for s in registry.list_tools()]

