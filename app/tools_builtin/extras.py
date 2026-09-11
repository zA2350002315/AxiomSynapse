"""extras.py — 其他工具（记忆体检/自动化/生图/网页抓取/会话信息/工具输出离线化/并行委派）。

相对独立的工具集合，不适合归入其他模块。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from app.structured import ToolContext
from app.state_schema import sp

def session_info(ctx: ToolContext) -> str:
    """返回当前会话上下文：thread_id / 当前模型 / 记忆条数（依赖注入示例：ctx 由框架注入）。"""
    mem = len(ctx.agent._memory.all()) if ctx.agent is not None else 0
    # thread_id / model 从 ContextVar 读（并发安全：多会话请求互不覆盖）
    tid = ctx.agent._thread_id_ctx.get() if ctx.agent is not None else ""
    mdl = ctx.agent._run_model_ctx.get() or (ctx.agent.model if ctx.agent is not None else "")
    return f"thread_id={tid or '-'} · model={mdl or '-'} · memory_count={mem}"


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

    ms = MemoryStore()  # 路径统一经 app.storage 解析（SA_MEMORY_PATH 可覆盖）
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
