"""skills.py — 技能系统工具。

SKILL.md 渐进式加载：list_skills/find_skill 只读 L0 索引（name/description），
load_skill 才读 L1 全文注入上下文；技能本质是外部不可信内容，load 走 HITL 审批。
"""
from __future__ import annotations

from typing import Dict, Optional

from app.services import skills_lib

# 技能文本全局缓存：skill_name -> 文本内容
# 技能文本运行期基本静态；变更（create/update/delete/导入）时由
# invalidate_caches 联动失效，全局缓存所有会话都能受益
_SKILL_TEXT_CACHE: Dict[str, Optional[str]] = {}
_SKILL_FILE_CACHE: Dict[str, Dict[str, Optional[str]]] = {}  # skill_name -> {path -> content}


def invalidate_caches(skill_name: Optional[str] = None) -> None:
    """失效 L1/L2 文本缓存（2026-09-11 Bug：技能 create/update/delete 后缓存仍旧）。

    - 不传 ``skill_name``：清空全部（与 skills_lib.invalidate_cache 的目录级失效对齐）；
    - 传名：只清该技能的全文与文件缓存。

    由 skills_lib.invalidate_cache 在写/删/导入后回调，避免更新技能后必须重启后端。
    """
    if skill_name is None:
        _SKILL_TEXT_CACHE.clear()
        _SKILL_FILE_CACHE.clear()
        return
    _SKILL_TEXT_CACHE.pop(skill_name, None)
    _SKILL_FILE_CACHE.pop(skill_name, None)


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
    """加载指定技能的 SKILL.md 全文（指令正文）并注入上下文；未找到返回错误信息。

    2026-09-07：添加全局缓存，避免重复读取文件和解析。
    """
    if skill_name in _SKILL_TEXT_CACHE:
        body = _SKILL_TEXT_CACHE[skill_name]
    else:
        body = skills_lib.load_skill_text(skill_name)
        _SKILL_TEXT_CACHE[skill_name] = body
    if body is None:
        return f"[skills] 未找到技能：{skill_name}。先 find_skill 检索可用技能。"
    skills_lib.note_skill_used(skill_name)  # 使用统计（生命周期：活跃度/淘汰排序）
    return body


def read_skill_file(skill_name: str, path: str) -> str:
    """读取技能目录内的引用文件（references/ 等，L2 惰性加载）。path 为技能目录内相对路径。

    2026-09-07：添加全局缓存，避免重复读取文件。
    """
    cache_key = f"{skill_name}:{path}"
    skill_cache = _SKILL_FILE_CACHE.setdefault(skill_name, {})
    if path in skill_cache:
        text = skill_cache[path]
    else:
        try:
            text = skills_lib.read_skill_file(skill_name, path)
        except ValueError as exc:
            return f"[skills] {exc}"
        skill_cache[path] = text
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
