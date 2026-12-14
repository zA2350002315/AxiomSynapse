"""tools_builtin.py — 主 Agent 内建工具实现与机制辅助函数（从 agent_engine.py 解耦）。

只包含模块级函数（task_*/skill_*/http_*/db_*/code_exec/powershell/delete_file/
parallel_delegate 等）与机制层辅助（写承诺门/拒绝检测/幻觉提醒判定），
无 ToolAgent 状态依赖。ToolAgent 通过 `from app.tools_builtin import (...)` 重新导入以保兼容。

提示词常量与构建器已抽离至 ``app/prompts.py``（P1.4 解耦），此处 re-export 保兼容。
"""
from __future__ import annotations

# ===== 子模块导入（从 tools_builtin.py 拆分）=====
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
from .disk import scan_disk_junk
from .kernel import (graph_inspect, cost_here, program_inspect,
                     graph_goto, graph_add_correction, materialize_now, restore_to,
                     state_get, state_set, state_diff, budget_status,
                     program_call)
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
from app.models.prompts import (  # noqa: F401 - 兼容再导出（提示词唯一真源在 app.prompts）
    HALLUCINATION_NUDGE,
    HALLUCINATION_NUDGE_HARD,
    PLANNER_PROMPT,
    REFUSAL_NUDGE,
    SYSTEM_PROMPT,
    build_system_prompt,
    build_planner_prompt,
)

# ============================================================================
# 幻觉提醒机制（行为检测，非关键词清单）：模型未调任何工具、用户请求为查询类、
# 回复却断言了具体数值/状态（本机状态/实时数据在训练数据中不存在）→ 软提示核实。
# 不做"对象关键词"特例（磁盘/天气/打印机…会无限膨胀）；检测的是行为模式。
# ============================================================================
_SPECIFIC_UNIT = re.compile(
    # 只保留「强状态断言信号」单位：具体容量/系统状态/版本/token/温度/毫秒。
    # 去掉 个/次/天/度 等超常见单位（"3个问题/试了2次/等了1天/30度" 全是正常表达，
    # 会高频误触发软提示，且只是软提醒、噪声代价高）。
    r"\d[\d,.\s]*(GB|MB|KB|TB|G\b|M\b|°C|℃|端口|进程|服务|版本|token|毫秒)"
    r"|(端口|进程|服务)\s*\d+",
    re.I)
_PATH_PAT = re.compile(r"[A-Za-z]:[\\/][\w\\/.\- ]+|/(?:[\w\-]+/)+[\w\-]+")


def _asserts_specifics(reply: str) -> bool:
    """回复是否断言了具体数值/路径（状态类断言信号，非常识数字）。"""
    t = (reply or "")
    return bool(_SPECIFIC_UNIT.search(t) or _PATH_PAT.search(t))


# ============================================================================
# 收尾引用校验（机制层，非 prompt）：查了不报 = 等于没查。
# 从成功工具输出中**确定性提取**应被最终回答引用的关键内容（数值/路径/URL），
# 收尾时若候选回答一个都没引用 → 引擎拦截一次，强制模型重写汇报。
# 全程纯正则匹配，零 LLM 判断——LLM 无法可靠判断"自己汇报清楚了没有"，
# 这层必须用代码实现（2026-08-28 随计划完成度守门一并落地）。
# ============================================================================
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
                # 路径字符类含空格（Windows "Program Files"），会贪婪吃到后续句子。
                # 判别：空格后的部分仍含 \ 或 / → 是路径内部空格，保留完整；
                # 否则是粘连的句子文本 → 截取首段。
                head, rest = tok.split(" ", 1)
                if not any(c in rest for c in "\\/"):
                    tok = head.rstrip(".,;")
            if tok not in seen and len(tok) >= 5:
                seen.add(tok)
                out.append(tok)
                # 文件名变体：最终回答常只写 "run.exe" 而非完整路径
                if any(c in tok for c in "\\/"):
                    base = tok.replace("\\", "/").rstrip("/").split("/")[-1]
                    if len(base) >= 4 and base not in seen:
                        seen.add(base)
                        out.append(base)
                if len(out) >= cap:
                    return out
    return out


# ============================================================================
# 写承诺门（机制层，非提示词特例）：请求需执行写/状态变更操作，但运行至今未成功
# 调用任何写工具时，引擎收尾前强制纠正——治"读后静默不写/确认未执行"的 LLM 默认行为
# （τ-bench 头号失败模式）。判定零额外 token：查询类由 _is_query_request 优先拦截；
# 非查询类先看 planner 建议工具是否写类（规划路径零成本），否则看状态变更动词清单
# （与 _QUERY_VERBS 对称，有限通用，不膨胀）。提示词只留通用原则，由本机制兜底。
# ============================================================================
_STATE_CHANGE_VERBS = (
    "取消", "退款", "退订", "修改", "更改", "改", "更新", "设置", "调整",
    "提交", "发送", "下单", "注册", "预约", "删除", "添加", "移除", "替换",
    "转账", "支付", "订购", "重置", "申请", "办理", "改地址", "改密码",
    "create", "cancel", "refund", "modify", "update", "set", "change",
    "submit", "send", "delete", "remove", "add", "replace", "transfer",
    "pay", "book", "register", "apply", "reset", "order",
)

# 写类工具名判定（首 token 动词匹配）已统一到 app.write_ops.is_write_action，
# 工具关键词清单 WRITE_ACTION_HINTS 亦为单一真源。

def _has_state_change_verb(text: str) -> bool:
    """用户请求是否含状态变更动词（写操作意图信号，非对象关键词）。"""
    t = (text or "").lower()
    return any(v.lower() in t for v in _STATE_CHANGE_VERBS)


def _requires_write(state: Any, sensitive: set) -> bool:
    """写承诺门：判断本请求是否应执行写操作（requires_write）。"""
    user = _last_user_text(state)
    if _is_query_request(user):           # 查询类 → 不写
        return False
    # 规划路径：planner 建议工具含写类 → 需写（零额外成本）
    plan = state.plan
    if isinstance(plan, list):
        for s in plan:
            if isinstance(s, dict):
                tool = str(s.get("tool", "") or "")
                if tool and _is_write_action(tool, sensitive):
                    return True
    # noplan/规划未建议：扫描**所有 user 轮次**是否含状态变更动词（不只看最后一条，
    # 避免 τ-bench 用户先说"cancel my order"、再回"yes"确认时漏判该写未写）
    for m in state.messages:
        if m.get("role") == "user" and _has_state_change_verb(m.get("content", "")):
            return True
    return False


# ============================================================================
# 拒绝检测（机制层，非提示词特例）：模型回复"做不到/无法"类短句但未尝试任何工具时，
# 引擎自动纠正重答一次——治"有工具却说做不到"的 LLM 默认拒绝行为。
# 提示词只留通用原则（工具优先），特殊场景由本机制兜底，避免提示词膨胀。
# ============================================================================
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

# 历史摘要压缩（裁剪历史的信息保留）：把被滑窗裁掉的对话片段压缩成摘要，
# 下轮起注入上下文——省 token 的同时不丢早期要点（目标/路径/结论/未完成项）。
SUMMARY_PROMPT = (
    "你是对话摘要器。把对话片段压缩成一份中文摘要，保留：用户的核心目标、"
    "关键事实（文件路径/数字/接口/表名等）、已确认的结论、未完成事项。"
    "只输出摘要正文，不要任何前缀或解释。"
)


# ============================================================================
# 长程任务编排工具（multi-day）：task_create/progress/resume/status/done
# 多步或跨会话任务先建任务 → 每步汇报 → 下次 task_resume 续跑（进度持久化 SQLite）
# ============================================================================










# ============================================================================
# 技能系统工具（模块级函数：主 Agent 与子 Agent 共用同一技能库）
# SKILL.md 渐进式加载：list_skills/find_skill 只读 L0 索引（name/description），
# load_skill 才读 L1 全文注入上下文；技能本质是外部不可信内容，load 走 HITL 审批。
# ============================================================================












# ============================================================================
# 内建本地工具（source=None 常驻，零子进程；遵循"能内建就不 MCP"原则）
# HTTP：标准库 urllib，任意 REST API 的万能接口
# SQLite：标准库 sqlite3，Agent 业务记忆落库（写操作自动进 HITL 审批）
# ============================================================================



# ============================================================================
# 结构化输出 Schema（LLM 输出校验：漂移 → StructuredOutputError → 可见降级）
# ============================================================================
class PlannerOutput(BaseModel):
    """规划器输出。needed=false 跳过规划；true 时 steps 为 3-6 步目标列表。

    steps 每项：``{"goal": 步骤目标, "expect_tools": [预期工具名...], "action": 补充说明}``

    ``expect_tools`` 是**计划完成度校验的契约**（2026-08-28 根治"任务没做完就收尾"引入）：
    引擎在 tool_node 执行成功后按工具名给首个匹配且未完成的步骤打勾；收尾时若仍有
    未完成步骤则拦截（不设 done），强制模型继续执行。填 ``[]`` 表示该步无需工具，
    引擎自动视为已完成。用 ``Any`` 是因为模型可能把 expect_tools 输出成字符串或缺失。

    parallel_groups：可并行的子任务组（U4 fan-out）。外层列表为「顺序阶段」，
    内层列表为「同阶段内互不依赖、可并发执行」的子任务描述。空列表表示无并行。
    """

    needed: bool = False
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    parallel_groups: List[List[str]] = Field(default_factory=list)


class ReflectOutput(BaseModel):
    """反思器输出。ok=true 回答通过；false 时 issues 给出回炉修订的具体问题。"""

    ok: bool = True
    issues: List[str] = Field(default_factory=list)
























































# ---- 内建工具注册收敛（2026-09-02 专项重构：工具注册解耦）----
# agent_engine 不再顶层 from app.tools_builtin import 22 个内建工具符号再逐一注册，
# 改由本函数一次性把常驻内建工具注册进 registry，收敛引擎的 import 面与注册点。
# 仅含 source=None 常驻工具（HTTP/SQLite 记忆/沙箱/生图/自动化/记忆体检）；
# 记忆/技能/任务/会话工具（remember/recall/skill_*/task_*）由 agent_engine 单独注册
# （它们依赖 agent 实例状态，不在此收敛）。


# 工具优先级：所有工具平等（priority=0），不做固定排序干预
# 模型根据任务场景自己判断用什么工具，TOOL_USAGE_HINT 提供场景引导
# 2026-09-07：移除固定优先级，避免限制模型选择
_TOOL_PRIORITIES = {}


def register_builtin_tools(registry: Any) -> List[str]:
    """将核心原语（source=None）、按需本地组（image/extra）与兼容别名（_legacy）注册进 registry。"""
    # 1. 核心原语（source=None，始终暴露给模型，严格控制默认工具数）
    core_read_only = {read_file, grep, glob, web_fetch, web_search}
    for _fn in (read_file, edit_file, write_file, delete_file, move_file,
                grep, glob, shell, web_fetch, web_search):
        registry.register(
            _fn,
            priority=_TOOL_PRIORITIES.get(_fn.__name__, 0),
            read_only=True if _fn in core_read_only else False,
        )

    # 2. 按需本地组（默认仅目录可见，由 activate_tools 按线程激活）
    for _fn in (image_gen, list_image_backends):
        registry.register(_fn, source="image", read_only=(_fn is list_image_backends))
    for _fn in (http_get, http_post, db_query, db_execute, memory_tidy, scan_disk_junk):
        registry.register(
            _fn,
            source="extra",
            read_only=(_fn in (http_get, db_query, scan_disk_junk)),
        )

    # 3. 历史兼容别名（source="_legacy"，不进 LLM Schema，但 registry.get/acall 100% 可调用）
    legacy_read_only = {read_file_lines, grep_code, glob_files, read_tool_output}
    for _fn in (read_file_lines, grep_code, glob_files, powershell, code_exec,
                create_directory, read_tool_output):
        registry.register(
            _fn,
            source="_legacy",
            read_only=True if _fn in legacy_read_only else False,
        )
    return [s.name for s in registry.list_tools()]

