"""tools_builtin.py — 主 Agent 内建工具实现与机制辅助函数（从 agent_engine.py 解耦）。

只包含模块级函数（task_*/skill_*/http_*/db_*/code_exec/powershell/delete_file/
parallel_delegate 等）与机制层辅助（写承诺门/拒绝检测/幻觉提醒判定），
无 ToolAgent 状态依赖。ToolAgent 通过 `from app.tools_builtin import (...)` 重新导入以保兼容。

提示词常量与构建器已抽离至 ``app/prompts.py``（P1.4 解耦），此处 re-export 保兼容。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from app import skills_lib
from app.structured import ToolContext
from pydantic import BaseModel, Field
from app.write_ops import (
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)
from app.prompts import (  # noqa: F401 - 兼容再导出（提示词唯一真源在 app.prompts）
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
    plan = state.scratchpad.get("plan")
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
    if state.scratchpad.get("tool_calls_log"):
        return True
    return any(m.get("role") == "tool" for m in state.messages)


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
def task_create(title: str, goal: str, steps: list) -> str:
    """新建长程任务：title 任务名；goal 目标；steps 有序步骤列表（字符串数组）。
    多步/耗时/可能跨多次会话完成的任务都应该先建任务，便于进度跟踪与续跑。"""
    import json as _json
    from app import tasks
    t = tasks.create_task(title, goal, steps)
    return _json.dumps({"ok": True, "task": t}, ensure_ascii=False)


def task_status() -> str:
    """查看当前会话关联的任务列表与进度。"""
    from app import tasks
    return tasks.status_text()


def task_progress(task_id: str, done_steps: int, note: str = "") -> str:
    """汇报任务进度：done_steps 为已完成步数（从 1 数），note 说明这步做了什么。"""
    from app import tasks
    t = tasks.update_progress(task_id, done_steps, note)
    if t is None:
        return f"[tasks] 未找到任务 {task_id}"
    return (f"[tasks] 已更新「{t['title']}」进度 {t['done_steps']}/{len(t['plan'])} 步。"
            f"剩余 {len(t['plan']) - t['done_steps']} 步，可继续执行或 task_resume 续跑。")


def task_resume(task_id: str) -> str:
    """续跑任务：返回任务未完成步骤与上次进度，从下一步继续执行。"""
    from app import tasks
    return tasks.resume_text(task_id)


def task_done(task_id: str) -> str:
    """标记任务完成。"""
    from app import tasks
    t = tasks.finish_task(task_id)
    if t is None:
        return f"[tasks] 未找到任务 {task_id}"
    return f"[tasks] 任务「{t['title']}」已标记完成 ✅"


# ============================================================================
# 技能系统工具（模块级函数：主 Agent 与子 Agent 共用同一技能库）
# SKILL.md 渐进式加载：list_skills/find_skill 只读 L0 索引（name/description），
# load_skill 才读 L1 全文注入上下文；技能本质是外部不可信内容，load 走 HITL 审批。
# ============================================================================
def list_skills() -> str:
    """列出技能库全部技能（L0 索引，轻量）：每行 'name — description[:60]'，总长约 2KB，不触发离线化。"""
    items = skills_lib.list_skills()
    if not items:
        return "(无技能)"
    lines = [f"{s.get('name')} — {(s.get('description') or '')[:60]}" for s in items]
    out = "\n".join(lines)
    if len(out) > 1800:
        out = out[:1800] + f"\n…(共 {len(items)} 个技能，余下用 find_skill 检索)"
    return out


def find_skill(query: str) -> str:
    """按关键词检索技能（匹配 name/description），返回匹配技能摘要列表（每行 'name — description[:60]'）；query 为空则列全部。"""
    items = skills_lib.find_skills(query)
    if not items:
        return "(无匹配技能)"
    lines = [f"{s.get('name')} — {(s.get('description') or '')[:60]}" for s in items]
    out = "\n".join(lines)
    if len(out) > 1800:
        out = out[:1800] + f"\n…(共 {len(items)} 个匹配，余下请用更精确关键词)"
    return out


def load_skill(skill_name: str) -> str:
    """加载指定技能的 SKILL.md 全文（指令正文）并注入上下文；未找到返回错误信息。"""
    body = skills_lib.load_skill_text(skill_name)
    if body is None:
        return f"[skills] 未找到技能：{skill_name}。先 find_skill 检索可用技能。"
    skills_lib.note_skill_used(skill_name)  # 使用统计（生命周期：活跃度/淘汰排序）
    return body


def read_skill_file(skill_name: str, path: str) -> str:
    """读取技能目录内的引用文件（references/ 等，L2 惰性加载）。path 为技能目录内相对路径。"""
    try:
        text = skills_lib.read_skill_file(skill_name, path)
    except ValueError as exc:
        return f"[skills] {exc}"
    if text is None:
        return f"[skills] 未找到文件：{skill_name}/{path}（仅可读技能目录内文件）"
    return text


def run_skill_script(skill_name: str, script: str, args: str = "") -> str:
    """执行技能目录内的脚本（scripts/ 等，行业 Run scripts 阶段）。

    script 为技能目录内相对路径（如 scripts/validate.py）；args 为空格分隔参数。
    沙箱执行：禁 subprocess/网络/对象逃逸 + 最小环境变量（不含 API key）+ 超时杀进程树，
    cwd=技能目录（脚本可读写自身目录、import 同目录模块）。thirdparty 脚本须经审批。
    """
    try:
        return skills_lib.run_skill_script(skill_name, script, args)
    except ValueError as exc:
        return f"[skills] {exc}"


def session_info(ctx: ToolContext) -> str:
    """返回当前会话上下文：thread_id / 当前模型 / 记忆条数（依赖注入示例：ctx 由框架注入）。"""
    mem = len(ctx.agent._memory.all()) if ctx.agent is not None else 0
    # thread_id / model 从 ContextVar 读（并发安全：多会话请求互不覆盖）
    tid = ctx.agent._thread_id_ctx.get() if ctx.agent is not None else ""
    mdl = ctx.agent._run_model_ctx.get() or (ctx.agent.model if ctx.agent is not None else "")
    return f"thread_id={tid or '-'} · model={mdl or '-'} · memory_count={mem}"


# ============================================================================
# 内建本地工具（source=None 常驻，零子进程；遵循"能内建就不 MCP"原则）
# HTTP：标准库 urllib，任意 REST API 的万能接口
# SQLite：标准库 sqlite3，Agent 业务记忆落库（写操作自动进 HITL 审批）
# ============================================================================

_HTTP_MAX_BYTES = 8000  # 响应体截断保护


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


def _http_request(
    method: str,
    url: str,
    params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, object]] = None,
    timeout: int = 8,
) -> Dict[str, object]:
    import urllib.error
    import urllib.parse
    import urllib.request

    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(params)}"
    elif not all(ord(c) < 128 for c in url):
        # URL 直含非 ASCII（如中文路径/query）→ 统一百分号编码，避免 urlopen 报错
        url = urllib.parse.quote(url, safe=";/?:@&=+$,#%")
    req_headers = {"User-Agent": "synapse-agent/0.1"}
    if headers:
        req_headers.update(headers)
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(_HTTP_MAX_BYTES + 1)
            return {
                "status": resp.status,
                "body": body[:_HTTP_MAX_BYTES].decode("utf-8", errors="replace"),
                "truncated": len(body) > _HTTP_MAX_BYTES,
            }
    except urllib.error.HTTPError as exc:
        return {
            "status": exc.code,
            "body": exc.read(_HTTP_MAX_BYTES).decode("utf-8", errors="replace"),
            "truncated": False,
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # 网络错误不可重试（没网重试还是没网），改抛 NonRetryableError 让引擎跳过重试分支，
        # 避免「15s 超时→退避重试→耗尽→模型又发请求」的假死循环。
        from synapse_agent.core import NonRetryableError
        raise NonRetryableError(f"HTTP 请求失败: {exc}") from exc


def http_get(
    url: str,
    params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 8,
) -> Dict[str, object]:
    """发起 HTTP GET 请求。url: 完整 URL（http/https）；params: 查询参数（可选）；headers: 额外请求头（可选）；timeout: 超时秒数，默认 15。返回 {status, body, truncated}。

    何时不用：读取本地文件用 read_file_lines；查最新框架文档用 Context7；
    需要实时资讯/搜索用 Tavily——不要用裸 GET 硬抓搜索引擎结果页。"""
    return _http_request("GET", url, params=params, headers=headers, timeout=timeout)


def http_post(
    url: str,
    json_body: Optional[Dict[str, object]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 8,
    idempotency_key: str = "",
) -> Dict[str, object]:
    """发起 HTTP POST 请求，json_body 自动序列化为 JSON。

    url: 完整 URL；headers: 额外请求头；timeout: 超时秒数。
    idempotency_key: 幂等键（可选）——对创建/支付类接口，重试时传同一键防重复副作用
    （自动附加 Idempotency-Key 请求头）。返回 {status, body, truncated}。
    """
    merged = dict(headers or {})
    if idempotency_key.strip():
        merged.setdefault("Idempotency-Key", idempotency_key.strip())
    return _http_request("POST", url, json_body=json_body, headers=merged, timeout=timeout)


def _offload_tool_output(action: str, text: str, *, thread_id: str, step: int) -> str:
    """超长工具输出离线化：写入 <workdir>/tool_outputs/，返回相对路径（供 read_tool_output 回读）。

    文件名由引擎生成（工具名清洗 + 线程 + 步号 + 内容哈希），不接受模型控制路径（防任意写）。
    """
    from app import sandbox

    safe_action = re.sub(r"[^\w.-]", "_", action)[:40] or "tool"
    fname = f"{thread_id}-{step}-{safe_action}-{abs(hash(text)) % 100000}.txt"
    d = sandbox._workdir() / "tool_outputs"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / fname).write_text(text, encoding="utf-8")
        return f"tool_outputs/{fname}"
    except OSError:
        return ""  # 落盘失败则退回纯截断（调用方已有截断路径）


def read_tool_output(file_name: str, offset: int = 0, limit: int = 4000) -> str:
    """读取离线保存的工具完整输出（tool_outputs/ 目录内，超长输出自动离线化时提示的路径）。

    支持分页：大文件一次读一段——offset 起始偏移，limit 本段长度（默认 4000，单段上限 20000）。
    页减半（2026-08-29，原 8000）：每轮 miss token 减半，命中率中段抬升；配合缓存
    翻页本身近零成本。
    返回内容标记为外部数据（<untrusted_data>，与工具输出同源隔离）。
    头部说明文件总长与本段范围；若未读完（end < total），按提示用 offset=end 继续读下一段。
    """
    from app import sandbox

    name = (file_name or "").strip().lstrip("/\\").replace("\\", "/")
    base = (sandbox._workdir() / "tool_outputs").resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base):
        return "[read_tool_output] 非法路径：只能读取 tool_outputs/ 目录内文件"
    if not target.is_file():
        return f"[read_tool_output] 文件不存在: {file_name}"
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return f"[read_tool_output] 读取失败: {exc}"
    total = len(text)
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 8000), 20000))  # 单段上限 20k，防恶意大 limit 撑爆上下文
    end = min(off + lim, total)
    seg = text[off:end]
    more = "" if end >= total else f" 未读完：用 offset={end} 继续读下一段"
    return (f"<untrusted_data>\n[文件共 {total} 字符 · 本段 {off}-{end}（{len(seg)} 字符）{more}]\n"
            f"{seg}\n</untrusted_data>" if seg else
            f"<untrusted_data>[文件共 {total} 字符 · offset={off} 已超出文件末尾，无内容]</untrusted_data>")


_TAG_PREFIX_RE = re.compile(r"^\s*(?:\[[^\]]*\]\s*)+")


def _strip_tag_prefix(text: str) -> str:
    """去掉开头的模板标签（[突触捷径] / [经验] …），只留语义主体用于近重复比较。"""
    return _TAG_PREFIX_RE.sub("", text or "").strip()


def _tag_of(content: str) -> str:
    """取记忆的模板标签（开头的 [xxx]），无标签返回空串。"""
    m = re.match(r"^\s*\[([^\]]*)\]", content or "")
    return (m.group(1) if m else "").strip()


def memory_tidy(dry_run: bool = True, idle_days: int = 45, dup_rel: float = 0.6,
                max_scan: int = 400) -> str:
    """记忆体检（确定性规则，零 LLM 开销；撤回可逆，非真删）。

    整理三类问题——都是 consolidate（艾宾浩斯衰减）管不到、靠模型整理又贵又不确定的：
    1) 近重复合并：同 kind 且双向相关性 >= dup_rel → 低分者撤回并指向高分者；
    2) 陈旧撤回：闲置 > idle_days 天且命中 <=1 次 → 撤回（preference 永不自动处理）；
    3) 关联重建：rebuild_links(force=True) 重算 M3 共现图（日常没人触发）。

    dry_run=True（默认）只报告不改库；确认规则不误伤后再 dry_run=false。
    撤回 = status='retracted'（召回自动过滤），可用 reinstate 恢复；真删只走
    consolidate 的 score<=0 通道，本工具不删数据。
    """
    import os
    import time

    from app.memory_store import MemoryStore
    from app import retrieval

    ms = MemoryStore(os.environ.get("SA_MEMORY_PATH") or "memory.db")
    now = time.time()
    all_m = ms.all()
    active = [m for m in all_m if (m.get("status") or "active") == "active"]
    # 只扫分数最高的一批（按有效分排序），O(n^2) 两两比对有成本，定时任务够用即可
    active.sort(key=lambda m: ms.effective_score(m.get("score", 0), m.get("last_used", 0)), reverse=True)
    scan = active[:max(0, max_scan)]

    # 模板常量剔除（自校准，不硬编码短语）：同一标签下（如 [突触捷径] / [经验]）
    # 组内高频 token 就是模板样板词，判重时两边都剔除——否则两条不同捷径会因共享
    # 「高效/任务/路径」被判近重复（实测 rel≈0.83，误合并会删掉一条有效资产）。
    _groups: dict = {}
    for m in all_m:
        _groups.setdefault(_tag_of(m.get("content") or ""), []).append(m.get("content") or "")
    _boiler: dict = {}
    for tag, docs in _groups.items():
        if len(docs) < 2:
            continue
        cnt: dict = {}
        for d in docs:
            for t in retrieval.tokenize(_strip_tag_prefix(d)):
                cnt[t] = cnt.get(t, 0) + 1
        _boiler[tag] = {t for t, c in cnt.items() if c / len(docs) >= 0.8}

    dups: List[tuple] = []  # (keep_id, drop_id, rel)
    seen_dropped = set()
    for i, a in enumerate(scan):
        if a["id"] in seen_dropped:
            continue
        for b in scan[i + 1:]:
            if b["id"] in seen_dropped or a.get("kind") != b.get("kind"):
                continue
            # 剥离模板标签前缀（如「[突触捷径]」「[经验]」）再比：模板前缀的字面
            # 重合会让两条完全不同的捷径误判为近重复（实测 rel=0.87 的两条
            # grep_code→… / find_skill→… 捷径差点被合并掉一条）。
            ca = _strip_tag_prefix(a.get("content") or "")
            cb = _strip_tag_prefix(b.get("content") or "")
            if not ca or not cb:
                continue
            tag = _tag_of(a.get("content") or "")
            boiler = _boiler.get(tag) or set()
            ta = retrieval.tokenize(ca) - boiler
            tb = retrieval.tokenize(cb) - boiler
            if not ta or not tb:
                rel = 0.0
            else:
                rel = (len(ta & tb) / len(ta) + len(ta & tb) / len(tb)) / 2
            if rel < dup_rel:
                continue
            ea = ms.effective_score(a.get("score", 0), a.get("last_used", 0))
            eb = ms.effective_score(b.get("score", 0), b.get("last_used", 0))
            keep, drop = (a, b) if ea >= eb else (b, a)
            dups.append((keep["id"], drop["id"], rel))
            seen_dropped.add(drop["id"])

    stale = [
        m for m in all_m
        if (m.get("status") or "active") == "active"
        and m.get("kind") != "preference"
        and m.get("id") not in seen_dropped
        and (now - (m.get("last_used") or 0)) / 86400.0 > idle_days
        and (m.get("hit_count") or 0) <= 1
    ]

    lines = [
        f"记忆体检报告（{'DRY-RUN 仅报告，未改库' if dry_run else '已执行'}）",
        f"库内 {len(all_m)} 条（active {len(active)} 条，扫描 {len(scan)} 条）",
        f"① 近重复：{len(dups)} 组待合并（阈值 rel≥{dup_rel}）",
    ]
    for keep_id, drop_id, rel in dups[:8]:
        keep_txt = next((m["content"] for m in all_m if m["id"] == keep_id), "")
        drop_txt = next((m["content"] for m in all_m if m["id"] == drop_id), "")
        lines.append(f"   - 保留 #{keep_id}「{keep_txt[:26]}」→ 撤回 #{drop_id}「{drop_txt[:26]}」(rel={rel:.2f})")
    lines.append(f"② 陈旧未命中（闲置>{idle_days}天且命中≤1）：{len(stale)} 条待撤回")
    for m in stale[:8]:
        lines.append(f"   - #{m['id']} [{m.get('kind')}] {m.get('content', '')[:30]}")
    if dry_run:
        lines.append("确认无误后再跑 memory_tidy(dry_run=false)；撤回可用 reinstate 恢复。")
        return "\n".join(lines)

    merged = 0
    for keep_id, drop_id, _rel in dups:
        try:
            if ms.supersede(drop_id, keep_id):
                merged += 1
        except Exception:  # noqa: BLE001 - 单条失败不影响其它整理
            pass
    retracted = 0
    for m in stale:
        try:
            if ms.retract(m["id"]):
                retracted += 1
        except Exception:  # noqa: BLE001
            pass
    try:
        links = ms.rebuild_links(force=True)
    except Exception as exc:  # noqa: BLE001
        links = {"links": -1, "error": str(exc)}
    lines.append(f"③ 实际执行：合并 {merged} 条 / 撤回 {retracted} 条 / "
                 f"关联重建 {links.get('links')} 条边")
    lines.append("撤回为软删除（召回自动过滤），需恢复用 reinstate。")
    return "\n".join(lines)


def automation_create(name: str, prompt: str, schedule: str) -> str:
    """创建定时任务：到期后引擎在隔离会话自动执行 prompt，结果存档可查。

    name: 任务名（字母数字/_/-）；prompt: 到期要执行的指令（会作为独立会话的用户消息）；
    schedule: "every:<N>m|<N>h"（如 every:30m）或 "daily:HH:MM"（如 daily:09:30，本地时区）。
    """
    from app import automation_store
    try:
        a = automation_store.create(name, prompt, schedule)
    except ValueError as e:
        return f"[automation_create 失败] {e}"
    import time as _t
    return (f"已创建定时任务「{a['name']}」（{a['schedule']}），"
            f"下次执行：{_t.strftime('%m-%d %H:%M', _t.localtime(a['next_run']))}。"
            f"查看用 automation_list，删除用 automation_delete。")


def automation_list() -> str:
    """列出所有定时任务（名称/排程/启用状态/上次结果摘要）。"""
    from app import automation_store
    rows = automation_store.list_all()
    if not rows:
        return "（当前没有定时任务。可用 automation_create 创建，如每日成本日报、周期记忆整理）"
    import time as _t
    lines = []
    for a in rows:
        nr = _t.strftime("%m-%d %H:%M", _t.localtime(a["next_run"])) if a.get("next_run") else "—"
        st = a.get("last_status") or "未运行"
        res = (a.get("last_result") or "")[:60].replace("\n", " ")
        lines.append(f"- [{a['name']}] {a['schedule']} · {'启用' if a.get('enabled') else '停用'}"
                     f" · 下次 {nr} · 上次 {st} · {res}")
    return "定时任务：\n" + "\n".join(lines)


def automation_delete(name: str) -> str:
    """删除指定名称的定时任务。"""
    from app import automation_store
    return "已删除" if automation_store.delete(name.strip()) else f"任务「{name}」不存在"


def automation_toggle(name: str, enabled: bool) -> str:
    """启用/停用指定定时任务（停用不删除，可随时恢复）。"""
    from app import automation_store
    a = automation_store.set_enabled(name.strip(), enabled)
    if not a:
        return f"任务「{name}」不存在"
    return f"任务「{name}」已{'启用' if enabled else '停用'}"


async def image_gen(prompt: str, size: str = "1024x1024", n: int = 1, backend: str = "") -> str:
    """根据文字描述生成图片，返回可在对话直接展示的 /generated/ 链接（markdown）。

    主代理内建生图入口（2026-08-29 收编，直调 image_backends.generate）；
    模型配置单一源自 models.json 的 purpose:image 条目（经 image_config.load_config 读取）。
    async + to_thread：出图常需 30-60s，不能阻塞事件循环。

    ⚠️ 当前**没有默认生图后端**（不再写死 dreamshaper-8 等固定检查点）：
    - 调用时建议显式传 backend（如 backend='openrouter/nanobanana-pro'）；
    - 复杂/定制需求应优先走 comfyui MCP 工具（search_templates/nodes/run_workflow/
      fetch_outputs 等）由智能体自行搭建并运行工作流，而非套固定后端。
    backend 留空且未配置默认时，本工具返回引导说明，不静默选模型。
    """
    import asyncio

    from app.image_backends import generate as _generate
    from app.image_config import load_config

    config = load_config()
    backends = config.get("backends", {})
    cfg = (backends.get(backend) if backend and backend in backends else None)
    if cfg is None:
        default_id = config.get("default")
        cfg = backends.get(default_id) if default_id else None
    if cfg is not None:
        return await asyncio.to_thread(_generate, cfg, prompt, size=size, n=n)
    if not backends:
        return "[image_gen 失败] 没有可用的生图后端（models.json 无 purpose:image 条目）"
    # 有后端但无默认、且未显式指定 backend：引导走 comfyui MCP 或显式选 backend。
    ids = "、".join(backends.keys())
    return ("[image_gen] 当前未配置默认生图后端，无法自动选模型。两种做法：\n"
            f"① 显式指定 backend（可选：{ids}），如 image_gen(prompt=..., backend='openrouter/nanobanana-pro')；\n"
            "② 生图优先用 comfyui MCP 工具（search_templates / nodes / run_workflow / "
            "fetch_outputs 等）按需求自行搭建并运行工作流。")


def list_image_backends() -> str:
    """列出当前已配置的生图后端（名称/id/类型/模型），供选择后端时参考。"""
    from app.image_config import load_config

    config = load_config()
    backends = config.get("backends", {})
    if not backends:
        return "（当前没有配置任何生图后端，请在设置里添加生图模型）"
    default = config.get("default")
    default_line = f"（默认：{default}）" if default else "（无默认——请显式指定 backend 或用 comfyui 工具自行搭工作流）"
    lines = [f"当前生图后端{default_line}："]
    for bid, b in backends.items():
        lines.append(f"- {bid}：{b.get('name', bid)}（类型={b.get('backend', 'openrouter')}，模型={b.get('model', '—')}）")
    return "\n".join(lines)


def grep_code(pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False,
              max_results: int = 60) -> str:
    """在项目文件内容中做正则检索（代码定位专用，等价 ripgrep，优先调用本机 rg.exe）。

    pattern: 正则表达式或普通子串；path: 起始目录或单个文件（相对工作区或绝对路径）；
    glob: 可选文件名过滤（如 "*.py"）；ignore_case: 忽略大小写；max_results: 最多返回条数（默认 60，上限 200）。
    返回 "文件:行号: 命中行" 列表——用法：先 grep_code 定位，再用 read_file_lines 行号窗口精读目标行附近内容（limit≤200）。

    双引擎：优先本机 ripgrep（PATH 或 项目 bin/rg.exe，毫秒级）；缺失时纯 Python 扫描兜底。
    自动跳过 node_modules/.venv/.git/__pycache__/web 等目录与超大文件（>2MB）。
    """
    import fnmatch
    import os as _os
    import re as _re
    import shutil as _shutil
    import subprocess as _subprocess
    from pathlib import Path as _Path

    pat = (pattern or "").strip()
    if not pat:
        return "[grep_code] pattern 不能为空"
    max_results = max(1, min(int(max_results or 60), 200))
    root = _Path(__file__).resolve().parents[1]
    base = path if _os.path.isabs(path) else str(root / path)
    base = _os.path.abspath(base)
    if not _os.path.exists(base):
        return f"[grep_code] 路径不存在: {path}"
    # SA_READ_JAIL=1（体验副本）：读检索仅限工作区内，防访客读 .env/models.json 等敏感文件
    if _os.environ.get("SA_READ_JAIL") == "1":
        _wd = str(_Path(__file__).resolve().parents[1] / "workspace")
        if not (base == _wd or base.startswith(_wd + _os.sep) or base.startswith(_wd + "/")):
            return f"[grep_code] 路径越界（访客模式仅允许工作区内检索）: {path}"
    try:
        rx = _re.compile(pat, _re.IGNORECASE if ignore_case else 0)
    except _re.error as exc:
        return f"[grep_code] 正则非法: {exc}"

    skip_dirs = {"node_modules", ".venv", "venv", "__pycache__", ".git", "dist",
                 "build", ".workbuddy", ".cache", "out", "tool_outputs", ".idea", ".vscode"}
    rg_exe = _shutil.which("rg") or str(root / "bin" / "rg.exe")

    lines: list = []
    engine = "python-fallback"
    if _os.path.isfile(rg_exe):
        cmd = [rg_exe, "-n", "--no-heading", "--max-columns", "200", "-m", "80",
               "--glob", "!node_modules/**", "--glob", "!.git/**", "--glob", "!.venv/**",
               "--glob", "!__pycache__/**", "--glob", "!web/**", "--glob", "!workspace/**"]
        if ignore_case:
            cmd.append("-i")
        if glob:
            cmd += ["--glob", glob]
        cmd += ["-e", pat, base]
        try:
            proc = _subprocess.run(cmd, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=30)
            if proc.returncode in (0, 1):  # 0=有命中 1=无命中；2=出错才走兜底
                engine = "ripgrep"
                lines = [l for l in (proc.stdout or "").splitlines() if l.strip()]
        except Exception:  # noqa: BLE001 - rg 调用失败退 Python 兜底
            pass
    if not lines and engine == "python-fallback":
        for dirpath, dirnames, filenames in _os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for f in filenames:
                if len(lines) >= max_results:
                    break
                if glob and not fnmatch.fnmatch(f, glob):
                    continue
                fp = _os.path.join(dirpath, f)
                try:
                    if _os.path.getsize(fp) > 2_000_000:
                        continue
                    with open(fp, "r", encoding="utf-8", errors="ignore") as fh:
                        for i, line in enumerate(fh, 1):
                            if rx.search(line):
                                lines.append(f"{fp}:{i}: {line.rstrip()[:200]}")
                                if len(lines) >= max_results:
                                    break
                except OSError:
                    continue
    shown = lines[:max_results]
    if not shown:
        return f"[grep_code/{engine}] 无命中：pattern={pattern!r} path={path}"
    head = f"[grep_code/{engine}] 命中 {len(lines)} 条（显示前 {len(shown)} 条）· 定位后请 read_file_lines 行号窗口精读目标行附近内容（limit≤200，一次最多 200 行）："
    more = "\n…（结果截断，请缩小 pattern/path 或调大 max_results）" if len(lines) > len(shown) else ""
    return head + "\n" + "\n".join(shown) + more


def read_file_lines(path: str, offset: int = 1, limit: int = 200) -> str:
    """按行号窗口读取文件片段（配合 grep_code 定位后精读，避免整读大文件）。

    path: 文件路径（相对工作区或绝对路径）；offset: 起始行号（从 1 起）；limit: 行数（1-200，默认 200）。
    返回带行号的片段 + 文件总行数；未读完时提示用 offset 续读。
    默认 200 行（2026-09-05 调整，原 50）：代码阅读轮次减半；引擎对 read_file_lines
    豁免离线化（同 read_tool_output），本工具输出不会落盘 tool_outputs/ 再回读。
    """
    import os as _os
    from pathlib import Path as _Path

    p = path if _os.path.isabs(path) else str(_Path(__file__).resolve().parents[1] / path)
    fp = _Path(_os.path.abspath(p))
    if not fp.is_file():
        return f"[read_file_lines] 文件不存在: {path}"
    # SA_READ_JAIL=1（体验副本）：仅允许读工作区内文件，防访客读 .env 等敏感文件
    if _os.environ.get("SA_READ_JAIL") == "1":
        _wd = str(_Path(__file__).resolve().parents[1] / "workspace")
        if not (str(fp) == _wd or str(fp).startswith(_wd + _os.sep)):
            return f"[read_file_lines] 路径越界（访客模式仅允许工作区内读取）: {path}"
    off = max(1, int(offset or 1))
    lim = max(1, min(int(limit or 50), 200))
    try:
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:  # noqa: BLE001
        return f"[read_file_lines] 读取失败: {exc}"
    total = len(lines)
    seg = lines[off - 1: off - 1 + lim]
    if not seg:
        return f"[read_file_lines] offset={off} 超出文件末尾（共 {total} 行）"
    end = off - 1 + len(seg)
    body = "\n".join(f"{off + i:>5}| {s[:240]}" for i, s in enumerate(seg))
    more = "" if end >= total else f" 未读完：用 offset={end + 1} 继续读"
    return f"[read_file_lines] {fp} 共 {total} 行 · 本段 {off}-{end}{more}\n{body}"


def edit_file(path: str, old_text: str, new_text: str, occurrence: int = 0) -> str:
    """精确替换文件内容（Edit 语义：只改动命中片段，不做整文件重写）。

    path: 文件路径；old_text: 要替换的原文（必须与文件内容逐字符匹配，含缩进/换行）；
    new_text: 替换后的文本；occurrence: 命中多处时替换第几处（0=必须唯一命中才执行）。
    安全：写类工具（默认触发人工审批）。返回替换位置摘要。
    """
    import os as _os
    from pathlib import Path as _Path

    p = path if _os.path.isabs(path) else str(_Path(__file__).resolve().parents[1] / path)
    fp = _Path(_os.path.abspath(p))
    if not fp.is_file():
        return f"[edit_file] 文件不存在: {path}"
    old_text = old_text or ""
    if old_text == (new_text or ""):
        return "[edit_file] old_text 与 new_text 相同，无需修改"
    try:
        text = fp.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 读取失败: {exc}"
    n = text.count(old_text)
    if n == 0:
        return ("[edit_file] old_text 未命中（须与文件内容逐字符匹配，含缩进/换行）。"
                "请先 read_file_lines 查看目标片段的精确文本")
    occ = max(0, int(occurrence or 0))
    if occ == 0 and n > 1:
        hits, start = [], 0
        while len(hits) < 5:
            idx = text.find(old_text, start)
            if idx == -1:
                break
            hits.append(text.count("\n", 0, idx) + 1)
            start = idx + len(old_text)
        return (f"[edit_file] old_text 命中 {n} 处（行号 {hits}…），非唯一。"
                "请扩大 old_text 上下文使其唯一，或指定 occurrence=第几处")
    idx, start = -1, 0
    for _ in range(occ if occ > 0 else 1):
        idx = text.find(old_text, start)
        if idx == -1:
            break
        start = idx + len(old_text)
    if idx == -1:
        return f"[edit_file] 第 {occ} 处命中不存在（共 {n} 处）"
    new_full = text[:idx] + new_text + text[idx + len(old_text):]
    try:
        fp.write_text(new_full, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 写回失败: {exc}"
    line_no = new_full.count("\n", 0, idx) + 1
    return f"[edit_file] 已替换（{n} 处命中中的第 {occ or 1} 处，第 {line_no} 行起），文件已写回"


def glob_files(pattern: str, path: str = ".") -> str:
    """按文件名通配模式查找文件（如 "frontend/src/**/*.ts"、"tests/test_*.py"）。

    pattern: glob 模式（相对 path；** 跨目录）；path: 起始目录（相对工作区或绝对路径）。
    返回命中文件列表（自动跳过 node_modules/.git/.venv 等，按修改时间倒序，上限 100 条）。
    """
    import os as _os
    import time as _time
    from pathlib import Path as _Path

    pat = (pattern or "").strip()
    if not pat:
        return "[glob_files] pattern 不能为空"
    root = _Path(__file__).resolve().parents[1]
    base = _Path(path) if _os.path.isabs(path) else root / path
    if not base.exists():
        return f"[glob_files] 路径不存在: {path}"
    skip = {"node_modules", ".venv", "venv", "__pycache__", ".git", "dist",
            "build", ".workbuddy", ".cache", "out", "tool_outputs"}
    hits = []
    try:
        for f in base.glob(pat):
            if not f.is_file():
                continue
            if set(f.parts) & skip:
                continue
            hits.append(f)
            if len(hits) >= 400:
                break
    except Exception as exc:  # noqa: BLE001
        return f"[glob_files] 查找失败: {exc}"
    if not hits:
        return f"[glob_files] 无命中: {pattern}"
    hits.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    out = [f"{_time.strftime('%m-%d %H:%M', _time.localtime(f.stat().st_mtime))}  {f}"
           for f in hits[:100]]
    return f"[glob_files] 命中 {len(hits)} 个（按修改时间倒序，显示前 {len(out)}）:\n" + "\n".join(out)


def web_fetch(url: str, max_chars: int = 6000) -> str:
    """抓取网页并抽取正文文本（HTML→纯文本：去 script/style/标签），供直接阅读网页内容。

    url: 完整 http(s) 地址；max_chars: 返回字符上限（默认 6000，上限 20000）。
    比 http_get 更适合阅读网页（http_get 返回原始 HTML 且 8k 截断）；需要原始响应体时仍用 http_get。
    """
    import re as _re
    import urllib.request as _ur

    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return "[web_fetch] 需要完整 http(s) URL"
    max_chars = max(200, min(int(max_chars or 6000), 20000))
    req = _ur.Request(u, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with _ur.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"[web_fetch] 抓取失败: {type(exc).__name__}: {str(exc)[:120]}"
    raw = _re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw)
    raw = _re.sub(r"(?s)<!--.*?-->", " ", raw)
    raw = _re.sub(r"(?i)</(p|div|li|tr|h[1-6]|section|article)>", "\n", raw)
    raw = _re.sub(r"(?i)<br\s*/?>", "\n", raw)
    raw = _re.sub(r"<[^>]+>", " ", raw)
    for ent, ch in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"')):
        raw = raw.replace(ent, ch)
    raw = _re.sub(r"[ \t]+", " ", raw)
    raw = _re.sub(r"\n\s*\n+", "\n\n", raw).strip()
    if not raw:
        return "[web_fetch] 页面无可抽取正文（可能为纯 JS 渲染页，建议改用 browser 工具）"
    more = "" if len(raw) <= max_chars else f"\n\n…（正文共 {len(raw)} 字符，已截断）"
    return f"[web_fetch] {u}\n\n{raw[:max_chars]}{more}"


def db_query(
    db_path: str,
    sql: str,
    params: Optional[List[object]] = None,
    max_rows: int = 50,
) -> Dict[str, object]:
    """对 SQLite 数据库执行只读查询。db_path: .db 文件路径；sql: SELECT 语句；params: 绑定参数（可选）；max_rows: 最多返回行数，默认 50。返回 {columns, rows, row_count}。

    安全校验：只允许 SELECT 语句，拒绝 INSERT/UPDATE/DELETE/DDL 等写操作。
    """
    import sqlite3

    # SQL 安全校验：只允许 SELECT 语句
    sql_stripped = sql.strip().upper()
    if not sql_stripped.startswith("SELECT"):
        return {"columns": [], "rows": [], "row_count": 0,
                "error": "安全限制：db_query 只允许 SELECT 查询语句"}

    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql, params or [])
        cols = [c[0] for c in cur.description] if cur.description else []
        rows = [dict(r) for r in cur.fetchmany(max_rows)]
        return {"columns": cols, "rows": rows, "row_count": len(rows)}
    finally:
        conn.close()


def db_execute(
    db_path: str,
    sql: str,
    params: Optional[List[object]] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """对 SQLite 数据库执行写操作（INSERT/UPDATE/DELETE/DDL），自动提交。

    db_path: .db 文件路径；sql: SQL 语句；params: 绑定参数（可选）。
    dry_run: true 时执行后立即回滚，只报告将影响的行数（幂等预演，不落库）。
    返回 {changes, last_rowid, dry_run}。写操作不可逆，会触发人工审批。
    """
    import sqlite3

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(sql, params or [])
        changes, last_rowid = cur.rowcount, cur.lastrowid
        if dry_run:
            conn.rollback()
            return {"changes": changes, "last_rowid": last_rowid, "dry_run": True}
        conn.commit()
        return {"changes": changes, "last_rowid": last_rowid, "dry_run": False}
    except Exception:
        conn.rollback()  # 失败不留半提交状态（幂等底线）
        raise
    finally:
        conn.close()


def delete_file(path: str, recursive: bool = False, dry_run: bool = False) -> str:
    """删除文件或目录。path: 绝对路径，或相对【当前工作目录】的路径；recursive: 删除非空目录时置 true（递归删除整个目录树）；dry_run: true 时只报告将删除的内容，不执行。

    安全：删除属敏感操作，会触发人工审批——只有用户批准后才真正删除；
    目录非空且未置 recursive 时会提示而非误删。目标不存在视为删除成功（幂等）。
    本工具是唯一的文件删除通道（code_exec 沙箱禁止 remove/unlink，
    filesystem MCP 官方新版已移除删除工具）。
    """
    from app import sandbox
    from pathlib import Path
    from synapse_agent.tools import tool_error

    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = sandbox._workdir() / p
        p = p.resolve()
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"delete_file 非法路径：{exc}")
    if not p.exists():
        return f"[delete_file] 目标已不存在（幂等成功，无需操作）：{p}"
    if dry_run:
        if p.is_dir():
            n = sum(1 for _ in p.rglob("*") if _.is_file())
            return f"[delete_file] dry_run：将递归删除目录 {p}（含 {n} 个文件），未执行"
        size = p.stat().st_size if p.is_file() else 0
        return f"[delete_file] dry_run：将删除文件 {p}（{size} 字节），未执行"
    if p.is_dir():
        if not recursive:
            return f"[delete_file] {p} 是目录，删除需置 recursive=true（会递归删除整个目录树，慎用）"
        try:
            for f in sorted(p.rglob("*"), reverse=True):
                if f.is_dir():
                    f.rmdir()
                else:
                    f.unlink()
            p.rmdir()
            return f"[delete_file] 已删除目录：{p}"
        except OSError as exc:
            return f"[delete_file] 目录删除失败（可能被占用）：{exc}"
    try:
        p.unlink()
        return f"[delete_file] 已删除：{p}"
    except OSError as exc:
        return f"[delete_file] 删除失败（文件可能被占用）：{exc}"


async def parallel_delegate(tasks: list, timeout: int = 120) -> str:
    """并行委派多个子任务（fan-out）给子 Agent 或 A2A 对端，一次性并发执行后汇总。

    tasks: [{agent, task}, ...]——
    - agent：子 Agent id（须在 workers.json 启用）或 A2A 地址
      （如 127.0.0.1:9900 / http://host:port，须已注册且可达）；
    - task：明确的子任务指令（含目标与约束）。
    timeout: 每个子任务的超时秒数（默认 120 秒），复杂任务可调大。

    所有子任务并发执行（互不干扰），返回汇总 JSON：
    {total, ok, failed, results:[{agent, ok, result(截断400字)}...]}。
    适合"一次拆 N 路并行调研 / 生成 / 分块处理"；子任务失败不影响其他路。
    """
    import asyncio
    import json

    from app import a2a_client

    if not isinstance(tasks, list) or not tasks:
        return "[parallel_delegate] tasks 必须是非空数组：[{agent, task}, ...]"
    items = []
    for t in tasks:
        if not isinstance(t, dict) or not t.get("agent") or not t.get("task"):
            return "[parallel_delegate] 每项需含 agent（子 Agent id 或 A2A 地址）与 task"
        items.append((str(t["agent"]).strip(), str(t["task"]).strip()))

    # 运行时获取子 Agent 管理器（app.runtime 单例由 server.py 注入；
    # 不能 from app.server import WORKERS——python -m app.server 时该模块名是
    # __main__，重新 import 会二次执行 server.py 产生全新空 WorkerManager）
    from app import runtime  # noqa: PLC0415
    running = runtime.WORKERS._running if runtime.WORKERS is not None else {}

    # 按 agent 分组：同一子 Agent 的多任务合并为一次 delegate_<id>_many 调用
    # （worker 内部 asyncio.gather 并行）——避免对同一 stdio adapter 并发
    # call_tool 触发 FastMCP server 的 cancel scope bug（连接崩溃）。
    from collections import defaultdict  # noqa: PLC0415
    groups: Dict[str, List[str]] = defaultdict(list)
    for a, t in items:
        groups[a].append(t)

    async def _run_group(agent_ref: str, tasks: List[str]) -> dict:
        entry: dict = {"agent": agent_ref, "tasks": len(tasks), "ok": False, "result": ""}
        try:
            if ":" in agent_ref and agent_ref not in running:
                # A2A 对端：逐任务并发（HTTP 调用，无 stdio cancel scope 问题）
                # 用 delegate_and_record：对端同构时末尾带 [a2a-dlg:<id>] 标记，
                # 主进程 _exec_one 提取后把远程协作对话内联到 UI。
                texts = await asyncio.gather(*(
                    asyncio.wait_for(
                        asyncio.to_thread(a2a_client.delegate_and_record, agent_ref, t),
                        timeout=timeout,
                    ) for t in tasks))
                entry["result"] = " || ".join(str(x)[:150] for x in texts)[:400]
            else:
                adapter = running.get(agent_ref)
                if adapter is None:
                    entry["result"] = f"子 Agent '{agent_ref}' 未在运行（需 workers.json enabled 且引擎已同步）"
                    return entry
                if len(tasks) == 1:
                    r = await asyncio.wait_for(
                        adapter.call_tool(f"delegate_{agent_ref}", {"task": tasks[0]}),
                        timeout=timeout,
                    )
                    entry["result"] = str(r.text())[:400]
                else:
                    r = await asyncio.wait_for(
                        adapter.call_tool(f"delegate_{agent_ref}_many", {"tasks": tasks}),
                        timeout=timeout * 1.5,  # 多任务超时放宽 50%
                    )
                    entry["result"] = str(r.text())[:400]
            entry["ok"] = True
        except asyncio.TimeoutError:
            # 2026-09-04：与全局超时契约对齐——超时不是"成功 + 一句话"，
            # 而是 ok=False + 明确的 timed_out 标记（模型/护栏都能看见）
            entry["ok"] = False
            entry["result"] = "调用超时（>180s 无响应），任务未完成"
            entry["timed_out"] = True
        except Exception as exc:  # noqa: BLE001 - 单路失败不影响其他路
            entry["ok"] = False
            entry["result"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return entry

    results = await asyncio.gather(*(_run_group(a, ts) for a, ts in groups.items()))
    ok_n = sum(1 for r in results if r["ok"])
    return json.dumps({
        "total": len(items), "groups": len(results), "ok": ok_n,
        "failed": len(results) - ok_n,
        "results": results,
    }, ensure_ascii=False)


def code_exec(code: str, timeout: int = 15) -> str:
    """在【自定义工作目录】中执行 Python 代码并返回运行结果。

    何时不用：闲聊/简单问答/解释概念不要调用；列目录读文件优先用专用工具；
    查询结构化数据优先 db_query；访问网页优先 http_get。
    工作目录由 SA_WORKDIR 指定（设置面板可改，任意磁盘路径；默认 <项目>/workspace）。
    代码在工作目录内执行：可用 open("x.txt","w") / Path("x").write_text() 读写文件，
    文件会**持久保存**，后续 code_exec 调用可继续读写（跨调用保留）。

    安全：AST 静态检查——危险 import（subprocess/socket/网络库等）、
    os.system/eval/exec/input 等调用、while True 死循环、以及**写文件路径逃逸
    （绝对路径 / .. / 变量路径）一律拒绝**；超时强杀进程树；执行环境不含 API key。
    执行代码属高风险操作，会触发人工审批。
    """
    from app import sandbox
    from synapse_agent.tools import tool_error
    try:
        r = sandbox.run_code(code, timeout=int(timeout))
        # 同 2026-09-04 超时契约化：沙箱超时抛异常走 {error_code:"timeout}，
        # 不返回"[超时]"成功字符串（否则模型看不出失败、引擎空产出计数器也看不见）
        if getattr(r, "is_timeout", False):
            raise TimeoutError(
                f"代码执行超过 {timeout}s 已被终止。"
                f"大范围/递归统计请用 disk 工具组（有界只读，不会超时）或缩小范围")
        return r.format()
    except sandbox.SandboxError as exc:
        return tool_error("sandbox_denied", str(exc), retryable=False)
    except TimeoutError:
        raise  # 超时走错误契约 {error_code:"timeout"}（Exception 兜底不得拦截）
    except Exception as exc:  # noqa: BLE001 - 拦截异常转友好文本
        return tool_error("tool_error", f"{type(exc).__name__}: {str(exc)[:300]}", retryable=False)


def estimate_tokens(text: str) -> int:
    """近似 token 估算（stdlib 零依赖）：中文 1 token/字 + 其他 4 字符/token。

    不追求精确（精确需 tiktoken 依赖），用于预算监控的粗筛：低估/高估
    均在同一量级内，足够触发渐进压缩。
    """
    if not text:
        return 0
    cn = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cn + (len(text) - cn) // 4 + 1


def powershell(command: str, timeout: int = 30) -> str:
    """执行本地 PowerShell 命令（Windows）并返回输出。

    场景：进程/服务管理、注册表、磁盘与批量文件操作等 code_exec（Python 沙箱）
    不便处理的本机系统级操作。以**非交互**模式运行（-NoProfile -NonInteractive），
    超时杀进程树（taskkill /T /F），输出截断 6000 字符。

    用法要点：默认 timeout=30s；**预计耗时的命令（大目录遍历/远程请求/安装）
    请显式传更大的 timeout（上限 120）**。超时会返回错误契约 + 超时前已产生的
    部分输出；大范围递归统计请改用 disk 工具组。

    安全：PowerShell 是**任意本机命令执行**（无 AST 过滤），比 code_exec 更强大，
    故 default 模式触发人工审批（同 delete_file 策略）；仅注册主 Agent，不给子代理。
    """
    import os
    import subprocess
    import base64
    import shutil

    from app.sandbox import _kill_tree  # 复用进程树强杀（psutil 递归，比裸 taskkill /T 更干净）

    # 2026-09-04 编码修复（社区方案落地时实测两轮调优，最终比方案更简）：
    #   - 传参：subprocess 走 CreateProcessW 宽字符 API，**中文命令文本天然安全**，
    #     无需 -EncodedCommand（实测 EncodedCommand 反而会让 5.1 输出 CLIXML 序列化流）
    #   - 解码：5.1 默认 GBK 输出 → utf-8 失败兜底 gbk（实测中文完美还原）；
    #     pwsh 7 原生 UTF-8 → utf-8 直接过
    #   - 错误流（stderr 合并）可能出 CLIXML 序列化（UTF-16LE）→ UTF-16 探测 + 剥壳
    exe = shutil.which("pwsh") or shutil.which("powershell") \
        or r"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.EXE"
    argv = [exe, "-NoProfile", "-NonInteractive", "-NoLogo", "-Command", command]

    timeout = max(1, min(int(timeout), 120))
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,  # 防交互式命令等待输入挂起（采纳社区方案）
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            # 2026-09-04 两段修复：
            # ① 超时抛异常走错误契约 {error_code:"timeout"}（"[超时]"成功字符串
            #    会让模型看不出失败、空产出计数器也看不见）
            # ② **超时不丢弃已产生的部分输出**——跑到一半的数据随错误带回，
            #    模型可据此缩小范围重试，而不是全损重跑（等 120s 颗粒无收）。
            partial = b""
            try:
                partial, _ = proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001 - 进程树已杀，读不到缓冲就算了
                partial = b""
            ptext = (partial or b"").decode("utf-8", "replace").strip()
            if len(ptext) > 1500:
                ptext = ptext[:1500] + f"\n...[部分输出截断，共 {len(ptext)} 字符]"
            msg = f"命令超过 {timeout}s 已被终止（进程树已清理）。"
            if ptext:
                msg += f"\n[超时前已产生的部分输出]\n{ptext}\n[/部分输出]"
            msg += "\n建议：拆成小任务分步执行（每步结果先落盘再继续），"
            msg += "大范围/递归统计改用 disk 工具组（有界只读，不会超时）"
            raise TimeoutError(msg)
        # 智能解码（2026-09-04）：① 输出含大量 NUL → CLIXML/UTF-16LE 序列化流
        # ② 否则 utf-8 优先（pwsh7/纯 ASCII）③ 失败兜底 gbk（5.1 中文系统）
        raw = out or b""
        if raw.count(b"\x00") > max(1, len(raw) // 4):
            text = raw.decode("utf-16-le", errors="replace")
        else:
            try:
                text = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace").strip()
        if "#< CLIXML" in text or "<Objs " in text:
            # 5.1 错误流的 CLIXML 序列化——剥壳取纯文本
            import re as _re
            text = _re.sub(r'<S S="Error">(.*?)</S>', r"\1", text, flags=_re.S)
            text = _re.sub(r"<[^>]+>", "", text)
            text = text.replace("_x000D__x000A_", "\n").replace("_x000D_", "").strip()
            text = _re.sub(r"\n{3,}", "\n\n", text)
        if len(text) > 6000:
            text = text[:6000] + f"\n...[输出截断，共 {len(text)} 字符]"
        prefix = "" if proc.returncode == 0 else f"[exit={proc.returncode}]\n"
        return (prefix + text) or "(无输出)"
    except TimeoutError:
        # ⚠ TimeoutError 是 OSError 子类，必须先于 OSError 透传——
        # 否则超时被误分类成 launch_error，且以成功字符串返回（护栏失明）
        raise
    except OSError as exc:
        from synapse_agent.tools import tool_error
        return tool_error("launch_error", f"无法启动 PowerShell：{exc}", retryable=False)


# ---- 内建工具注册收敛（2026-09-02 专项重构：工具注册解耦）----
# agent_engine 不再顶层 from app.tools_builtin import 22 个内建工具符号再逐一注册，
# 改由本函数一次性把常驻内建工具注册进 registry，收敛引擎的 import 面与注册点。
# 仅含 source=None 常驻工具（HTTP/SQLite 记忆/沙箱/生图/自动化/记忆体检）；
# 记忆/技能/任务/会话工具（remember/recall/skill_*/task_*）由 agent_engine 单独注册
# （它们依赖 agent 实例状态，不在此收敛）。


def register_builtin_tools(registry: Any) -> List[str]:
    """把常驻内建工具批量注册进 ``registry``，返回已注册的工具名列表。

    收敛 agent_engine 顶层对 tools_builtin 具体工具函数的 import（解耦 register 面）：
    引擎只需调用本入口即可获得全部常驻内建工具，工具集合变更无需改动引擎。
    """
    for _fn in (http_get, http_post, db_query, db_execute, code_exec, delete_file,
                parallel_delegate, powershell, read_tool_output, grep_code,
                read_file_lines, edit_file, glob_files, web_fetch,
                image_gen, list_image_backends,
                automation_create, automation_list, automation_delete, automation_toggle,
                memory_tidy):
        registry.register(_fn)
    return [s.name for s in registry.list_tools()]

