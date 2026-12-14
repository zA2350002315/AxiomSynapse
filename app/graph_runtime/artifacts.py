"""graph_runtime/artifacts.py — 产物登记采集辅助。"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from app.models.image_backends import publish_local_image
from app.services import artifacts

logger = logging.getLogger("synapse_agent.graph_runtime.artifacts")

IMG_FILE_RE = re.compile(
    r"(?:file:///+)?((?:[A-Za-z]:[\\/]|/)[^\"'\n<>\)\]]+?\.(?:png|jpe?g|webp|gif))", re.I)

def publish_image_artifacts(text: str) -> Tuple[str, List[str]]:
    """发布文本中的本地图片为 /generated/ URL。返回 (改写后文本, 发布 URL 列表)。"""
    if not text:
        return text, []
    urls = []
    seen = {}

    def _sub(m):
        raw_path = m.group(1).replace("\\/", "/")
        key = raw_path.lower()
        if key not in seen:
            seen[key] = publish_local_image(raw_path)
        url = seen[key]
        if url:
            urls.append(url)
            return url
        return m.group(0)  # 发布失败（文件不存在等）→ 原样保留

    out = IMG_FILE_RE.sub(_sub, text)
    return out, urls

WRITE_ACTIONS = {"write_file", "move_file", "edit_file", "delete_file"}  # 2026-09-07：修正——write_file/move_file 是 filesystem MCP 真实工具

MIN_YIELD_CHARS = 8
STATE_CHANGE_TOOLS = WRITE_ACTIONS | {
    "delete_file", "db_execute", "edit_file", "create_dir",
}

def is_empty_yield(result: Any) -> bool:
    """工具结果是否"无产出"：失败（含超时）或实质内容过短。"""
    if not getattr(result, "ok", False):
        return True  # 失败/超时都算无产出：模型拿不到可行动的数据
    if getattr(result, "name", "") in STATE_CHANGE_TOOLS:
        return False
    txt = str(getattr(result, "result", "") or "").strip()
    return len(txt) < MIN_YIELD_CHARS

PATH_RE = re.compile(r'([A-Za-z]:\\[^\s"\'<>|]+|/(?:[^/\s"\'<>|]*/)*[^\s"\'<>|]+)')

DELIVERABLE_EXTS = {
    ".docx", ".pdf", ".pptx", ".xlsx", ".xls", ".csv", ".md", ".txt", ".rtf", ".epub",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff",
    ".mp4", ".webm", ".mov", ".avi", ".mkv", ".m4v",
    ".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac",
    ".html", ".htm",
}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff"}
SKIP_DIR_PARTS = {"node_modules", ".venv", "__pycache__", ".git", "dist", "build",
                   "target", ".workbuddy", "out", ".cache", "tmp", "temp", ".idea", ".vscode",
                   "workspace", "tool_outputs", "artifacts"}

def is_deliverable(p: str) -> bool:
    """落盘文件是否值得沉淀为产物（按扩展名 + 所在目录过滤）。"""
    ext = os.path.splitext(p)[1].lower()
    if ext not in DELIVERABLE_EXTS:
        return False
    parts = set(os.path.normpath(p).split(os.sep))
    return not (parts & SKIP_DIR_PARTS)

def art_reg_image(thread_id: str, tool: str, url: str) -> None:
    try:
        from urllib.parse import urlparse
        p = urlparse(url)
        name = url.rsplit("/", 1)[-1]
        if p.scheme in ("http", "https"):
            artifacts.add(thread_id=thread_id, type="image", name=name, uri=url,
                          source=tool, meta={"tool": tool})
            return
        root = artifacts.DB_PATH.parent
        web = root / "web"
        if url.startswith("/generated/"):
            src = str(web / "generated" / url[len("/generated/"):])
        elif os.path.isabs(url):
            src = url
        else:
            src = str(root / url.lstrip("/"))
        rel = artifacts.stage_deliverable(src, thread_id, name, "image")
        uri = rel if rel else url
        artifacts.add(thread_id=thread_id, type="image", name=name, uri=uri,
                      source=tool, meta={"tool": tool, "staged": rel is not None})
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)

def art_reg_file(thread_id: str, tool: str, text: str) -> None:
    try:
        seen = set()
        for m in PATH_RE.finditer(text or ""):
            p = m.group(1)
            if p in seen:
                continue
            seen.add(p)
            if not os.path.exists(p) or not os.path.isfile(p):
                continue
            if not is_deliverable(p):
                continue  # 源码 / 配置 / 日志 / 缓存 / 构建中间产物一律不登记
            ext = os.path.splitext(p)[1].lower()
            atype = "image" if ext in IMG_EXTS else "file"
            rel = artifacts.stage_deliverable(p, thread_id, os.path.basename(p), atype)
            uri = rel if rel else p
            artifacts.add(thread_id=thread_id, type=atype, name=os.path.basename(p), uri=uri,
                          source=tool, meta={"size": os.path.getsize(p), "ext": ext, "staged": rel is not None})
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)

def preview_input(msgs: List[Dict[str, Any]], max_each: int = 400) -> str:
    """取最后几条非 system 消息压缩为可读预览，供可视化节点 input 展示。"""
    recent = [m for m in msgs if m.get("role") in ("user", "tool")][-2:]
    if not recent:
        return ""
    parts = []
    for m in recent:
        role = m.get("role", "?")
        content = str(m.get("content", "") or "")
        if len(content) > max_each:
            content = content[:max_each] + "…"
        parts.append(f"[{role}] {content}")
    return "\n".join(parts)
