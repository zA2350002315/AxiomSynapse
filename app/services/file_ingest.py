"""文件摄取：类型识别 + 安全保存 + 文本提取（供上传附件与 agent 分析使用）。

覆盖：
- 文本类（txt/md/csv/json/代码/日志等）：UTF-8 读取，超长截断；
- Office（docx/xlsx/pptx）：**标准库 zipfile + XML 提取**（不依赖第三方库）：
  docx 取 document.xml 的 <w:t>；xlsx 取 sharedStrings + sheet 单元格；pptx 取 slide 的 <a:t>；
- PDF：pypdf 提取文本（分页）；
- 图片（png/jpg/gif/webp/bmp）：头部解析宽高/格式（不装 PIL）；
- 其它二进制：只给元信息，不提取内容。

保存路径：<工作目录>/uploads/<thread_id>/<文件名>（与自定义工作目录闭环，用户可直接看到文件）。
"""
from __future__ import annotations

import io
import re
import struct
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

MAX_BYTES = 20 * 1024 * 1024        # 单文件上限 20MB
PREVIEW_CHARS = 60_000              # 注入上下文的提取文本上限（防爆 token）
_INGEST_LOCK = threading.Lock()

TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp", ".cs", ".go",
    ".rs", ".rb", ".php", ".sh", ".bat", ".ps1", ".sql", ".html", ".htm", ".css", ".scss",
    ".toml", ".ini", ".cfg", ".conf", ".log", ".env", ".gitignore", ".dockerfile", ".ipynb",
}
OFFICE_EXTS = {".docx", ".xlsx", ".pptx"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
PDF_EXTS = {".pdf"}

# docx/xlsx/pptx 内嵌 XML 的 namespace 前缀映射（标准 office 命名）
_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "sst": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
}


@dataclass
class IngestedFile:
    id: str
    name: str
    size: int
    kind: str            # text / office / pdf / image / binary
    mime: str
    path: str
    preview: str = ""    # 提取文本（截断）或元信息
    note: str = ""       # 补充说明（如"图片无视觉/PDF 无文本层"）
    meta: Dict[str, object] = field(default_factory=dict)


def _safe_name(name: str) -> str:
    """文件名清洗：只保留 basename，防路径穿越；空名兜底。"""
    name = Path(name or "file").name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return name[:120] or "file"


def _head_bytes(data: bytes) -> str:
    """图片头部解析 → 格式/宽高（PNG/JPEG/GIF/WebP/BMP）。"""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return f"PNG {w}×{h}"
        if data[:3] == b"\xff\xd8\xff":
            i, w, h = 2, 0, 0
            while i < min(len(data), 65536):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return f"JPEG {w}×{h}"
                seg = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seg
            return "JPEG"
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return f"GIF {w}×{h}"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "WebP"
        if data[:2] == b"BM":
            return "BMP"
        if b"<svg" in data[:512].lower():
            return "SVG（矢量）"
    except Exception:  # noqa: BLE001
        pass
    return "图片"


def _extract_docx(data: bytes, limit: int) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    # 段落按 </w:p> 分行，取 <w:t> 文本
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
    texts = []
    for p in paras:
        t = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S))
        if t.strip():
            texts.append(t)
    return "\n".join(texts)[:limit]


def _extract_xlsx(data: bytes, limit: int) -> str:
    import xml.etree.ElementTree as ET
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(z.read("xl/sharedStrings.xml").decode("utf-8", "replace"))
            for si in sroot.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si"):
                shared.append("".join(t.text or "" for t in si.iter(
                    "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")))
        rows_out = []
        for sheet in sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
            root = ET.fromstring(z.read(sheet).decode("utf-8", "replace"))
            for row in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row"):
                cells = []
                for c in row:
                    v = c.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v")
                    t = c.get("t")
                    if t == "s" and v is not None and v.text and v.text.isdigit():
                        idx = int(v.text)
                        cells.append(shared[idx] if idx < len(shared) else v.text)
                    elif v is not None:
                        cells.append(v.text or "")
                if cells:
                    rows_out.append(" | ".join(cells))
        return "\n".join(rows_out)[:limit]


def _extract_pptx(data: bytes, limit: int) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        texts = []
        for name in sorted(n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)):
            xml = z.read(name).decode("utf-8", "replace")
            t = "".join(re.findall(r"<a:t[^>]*>(.*?)</a:t>", xml, re.S))
            if t.strip():
                texts.append(t)
    return "\n".join(texts)[:limit]


def _extract_pdf(data: bytes, limit: int) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages, total = [], 0
    for page in reader.pages[:60]:  # 最多 60 页
        t = (page.extract_text() or "").strip()
        if t:
            pages.append(t)
            total += len(t)
            if total >= limit:
                break
    return "\n".join(pages)[:limit]


def ingest_file(data: bytes, name: str, thread_id: str = "default",
                workdir: Optional[Path] = None) -> IngestedFile:
    """保存 + 提取。返回 IngestedFile；超限抛 ValueError。"""
    with _INGEST_LOCK:
        return _ingest_file(data, name, thread_id, workdir)


def _ingest_file(data: bytes, name: str, thread_id: str,
                 workdir: Optional[Path]) -> IngestedFile:
    if len(data) > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB 上限")
    wd = workdir or _upload_root()
    # thread_id 直接来自 HTTP 入参（/api/upload 表单字段）：未净化会被 ../../ 穿越出
    # 上传根目录，进而在任意位置 mkdir + 写文件
    sub = wd / "uploads" / (_safe_name(thread_id or "default") or "default")
    sub.mkdir(parents=True, exist_ok=True)

    safe = _safe_name(name)
    # 重名加时间戳，避免覆盖
    final = sub / safe
    n = 0
    while final.exists():
        n += 1
        stem, suffix = Path(safe).stem, Path(safe).suffix
        final = sub / f"{stem}_{datetime.now().strftime('%H%M%S')}_{n}{suffix}"
    final.write_bytes(data)

    ext = Path(safe).suffix.lower()
    size = len(data)
    preview, kind, note = "", "binary", ""
    if ext in TEXT_EXTS:
        try:
            text = data.decode("utf-8")
            kind, preview = "text", text[:PREVIEW_CHARS]
            if len(text) > PREVIEW_CHARS:
                note = f"文本较长（{len(text)} 字符），仅预览前 {PREVIEW_CHARS} 字符；可 read_file 读取全文"
        except UnicodeDecodeError:
            kind, preview, note = "binary", "", "文本解码失败（可能是二进制）"
    elif ext in OFFICE_EXTS:
        try:
            kind = "office"
            if ext == ".docx":
                preview = _extract_docx(data, PREVIEW_CHARS)
            elif ext == ".xlsx":
                preview = _extract_xlsx(data, PREVIEW_CHARS)
            else:
                preview = _extract_pptx(data, PREVIEW_CHARS)
            if not preview.strip():
                note = "未提取到文本（可能是空文件或纯图片型文档）"
        except Exception as exc:  # noqa: BLE001
            kind, preview, note = "binary", "", f"Office 解析失败：{type(exc).__name__}"
    elif ext in PDF_EXTS:
        kind = "pdf"
        try:
            preview = _extract_pdf(data, PREVIEW_CHARS)
            if not preview.strip():
                note = "未提取到文本（扫描件/无文本层 PDF，需 OCR）"
        except Exception as exc:  # noqa: BLE001
            kind, preview, note = "binary", "", f"PDF 解析失败：{type(exc).__name__}"
    elif ext in IMAGE_EXTS:
        kind = "image"
        preview = _head_bytes(data)
        note = "当前模型无视觉能力，仅提供元信息；图片已保存，可交图像类工具处理"
    else:
        note = "未知/二进制类型，未提取内容"

    return IngestedFile(
        id=f"f-{datetime.now().strftime('%H%M%S%f')}",
        name=safe, size=size, kind=kind, mime=ext.lstrip(".") or "bin",
        path=str(final), preview=preview, note=note,
    )


def upload_root(workdir: Optional[Path] = None) -> Path:
    return _upload_root(workdir)


def _upload_root(workdir: Optional[Path] = None) -> Path:
    if workdir is not None:
        return workdir
    from app.infra import sandbox
    return sandbox._workdir()


def attachment_to_prompt(att: Dict) -> str:
    """把附件信息转成注入 agent 上下文的提示文本。"""
    name = att.get("name") or att.get("file") or "附件"
    path = att.get("path") or att.get("id") or ""
    kind = att.get("kind") or att.get("type") or "file"
    note = att.get("note") or ""
    preview = (att.get("preview") or "").strip()
    lines = [f"[附件] {name}（{kind} · {att.get('size', 0)} 字节 · 已保存到 {path}）"]
    if note:
        lines.append(f"  说明：{note}")
    if preview:
        lines.append(f"  内容预览：\n{preview[:PREVIEW_CHARS]}")
    lines.append("  提示：如需要更完整内容，用 read_file / code_exec 读取该路径；分析后可向用户汇报结论。")
    return "\n".join(lines)
