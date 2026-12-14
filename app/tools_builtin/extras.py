"""extras.py — 其他工具（记忆体检/自动化/生图/网页抓取/会话信息/工具输出离线化/并行委派）。

相对独立的工具集合，不适合归入其他模块。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from app.services.structured import ToolContext
from app.services.state_schema import sp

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
    from app.infra import sandbox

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
    from app.infra import sandbox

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

    from app.memory.store import MemoryStore
    from app.memory import retrieval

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

    from app.models.image_backends import generate as _generate
    from app.models.image_config import load_config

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
    from app.models.image_config import load_config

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
