"""graph_runtime/artifacts.py — 产物登记采集辅助。

全程 try/except 包裹，不影响主流程。包含：
- 本地图片发布为 /generated/ URL
- 空产出判定
- 交付物格式白名单
- 图片/文件产物登记
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from app.models.image_backends import publish_local_image
from app.services import artifacts

logger = logging.getLogger("synapse_agent.graph_runtime.artifacts")

# 统一在此把本地图片发布为同源 /generated/ URL 并原位改写文本——模型、前端画廊、
# Markdown 内嵌三方全部可用。file:// 形式一并改写，防止模型把 file:// 抄进回复。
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


# ===== 产物登记采集辅助（不影响主流程，全程 try/except 包裹）=====
# 收窄采集：仅「显式落盘文件」的写操作触发产物登记；
# 去掉 code_exec（其输出是脚本/构建产物/执行日志，非交付物），
# 去掉 create_directory（建目录不产生文件）。
WRITE_ACTIONS = {"write_file", "move_file", "edit_file", "delete_file"}  # 2026-09-07：修正——write_file/move_file 是 filesystem MCP 真实工具

# 空产出判定阈值：工具返回实质内容少于该字符数视为"无产出"（2026-09-04）。
# 起因：C 盘扫描任务 18 次工具调用全部 ok=true 但产出为空/超时，模型连换 8 种方法
# 跑到 39 步——现有护栏（连续失败 / 同参数重复）认不出"成功但空产出"。
# 阈值取 8：中文信息密度高，20 字已是实质回答；真正"空产出"是 0~3 字或纯空白
MIN_YIELD_CHARS = 8
# 写类工具成功即完成使命，短输出（"已写入"）不算空产出
STATE_CHANGE_TOOLS = WRITE_ACTIONS | {
    "delete_file", "db_execute", "edit_file", "create_dir",
}


def is_empty_yield(result: Any) -> bool:
    """工具结果是否"无产出"：失败（含超时）或实质内容过短。

    只针对读/查询类工具——写类工具的短输出（"已写入 3 行"）是正常成功信号。
    """
    if not getattr(result, "ok", False):
        return True  # 失败/超时都算无产出：模型拿不到可行动的数据
    if getattr(result, "name", "") in STATE_CHANGE_TOOLS:
        return False
    txt = str(getattr(result, "result", "") or "").strip()
    return len(txt) < MIN_YIELD_CHARS


PATH_RE = re.compile(r'([A-Za-z]:\\[^\s"\'<>|]+|/(?:[^/\s"\'<>|]*/)*[^\s"\'<>|]+)')

# 产物格式白名单：只沉淀「真正的交付物」，对齐 WorkBuddy present_files 设计哲学
# —— 只呈现新生成的交付物，不呈现源码 / 中间产物 / 配置 / 日志 / 缓存。
DELIVERABLE_EXTS = {
    # 文档
    ".docx", ".pdf", ".pptx", ".xlsx", ".xls", ".csv", ".md", ".txt", ".rtf", ".epub",
    # 图片
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff",
    # 视频
    ".mp4", ".webm", ".mov", ".avi", ".mkv", ".m4v",
    # 音频
    ".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac",
    # 网页 / 可交付
    ".html", ".htm",
}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff"}
# 噪声目录：即便命中白名单也跳过（依赖 / 构建 / 缓存 / 版本库 / 工作区）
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
            # 远程 URL（如 image_gen 返回的图床地址），无法本地化，直接登记
            artifacts.add(thread_id=thread_id, type="image", name=name, uri=url,
                          source=tool, meta={"tool": tool})
            return
        # 本地路径：/generated/...（web 内）或绝对路径 -> 复制到统一目录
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
            # 复制到统一产物目录，uri 指向副本（原件保留）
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
