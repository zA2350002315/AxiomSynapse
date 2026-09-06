"""文件 / 工作目录 / 上传 域 HTTP 路由处理器（从 server.py 外置）。

handler 签名：``def handle_xxx(h)`` / ``def handle_xxx(h, body)``；``h`` 为 server.Handler 实例，
共享状态经 ``h.svc`` 访问。上传/浏览直接读 ``h.headers`` / ``h.rfile`` / ``h.path``。
"""
import os
from pathlib import Path
from email import policy
from email.parser import BytesParser
from urllib.parse import urlparse, parse_qs


def handle_browse(h):
    """GET /api/browse?path=... —— 目录浏览器（盘符 / 子目录 / 上级）。"""
    q = parse_qs(urlparse(h.path).query)
    raw = (q.get("path") or [""])[0].strip().strip('"').strip("'")
    try:
        if not raw:
            # 顶层：Windows 盘符 / POSIX 根
            if os.name == "nt":
                roots = [f"{d}:\\" for d in "CDEFGH" if Path(f"{d}:\\").exists()]
            else:
                roots = ["/"]
            h._success({"path": "", "parent": None, "dirs": roots, "is_root": True})
            return
        p = Path(raw).expanduser()
        if not p.is_dir():
            h._error(404, f"目录不存在或不可访问：{raw}", "NOT_FOUND")
            return
        dirs = sorted(
            (str(d) for d in p.iterdir() if d.is_dir() and not d.name.startswith("$")),
            key=lambda s: s.lower(),
        )
        parent = str(p.parent) if p.parent != p else None
        h._success({"path": str(p), "parent": parent, "dirs": dirs[:300],
                     "is_root": False})
    except PermissionError:
        h._error(403, "无权限访问该目录", "FORBIDDEN")
    except OSError as exc:
        h._error(500, f"读取目录失败：{exc}", "INTERNAL_ERROR")


def handle_browse_post(h, body):
    """POST /api/browse —— 目录选择器辅助：{action:"mkdir", path} 新建文件夹（无副作用切换）。"""
    act = (body or {}).get("action")
    if act == "mkdir":
        target = str((body or {}).get("path") or "").strip()
        if not target:
            h._error(400, "缺少 path", "INVALID_PARAM")
            return
        try:
            p = Path(target).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            h._success({"ok": True, "path": str(p)})
        except OSError as exc:
            h._error(500, f"创建失败：{exc}", "INTERNAL_ERROR")
        return
    h._error(400, "未知操作（仅支持 mkdir）", "INVALID_PARAM")
    return


def handle_upload(h):
    """POST /api/upload（multipart/form-data: file + thread_id）—— 保存到工作目录 + 提取预览。"""
    from app import file_ingest
    try:
        length = int(h.headers.get("Content-Length", 0))
        if length <= 0 or length > file_ingest.MAX_BYTES + 1024 * 1024:
            h._error(400, f"请求体为空或超过 {file_ingest.MAX_BYTES // 1024 // 1024}MB 上限", "INVALID_PARAM")
            return
        raw = h.rfile.read(length)
        ctype = h.headers.get("Content-Type", "")
        msg = BytesParser(policy=policy.default).parsebytes(
            ("MIME-Version: 1.0\r\nContent-Type: " + ctype + "\r\n\r\n").encode() + raw)
        thread_id = "default"
        files = []
        for part in msg.iter_parts():
            disp = part.get("Content-Disposition", "")
            if "form-data" not in disp:
                continue
            filename = part.get_filename()
            if filename is None:
                if part.get_param("name", header="content-disposition") == "thread_id":
                    thread_id = (part.get_payload(decode=True) or b"").decode("utf-8", "replace").strip()[:64]
                continue
            data = part.get_payload(decode=True) or b""
            if data:
                files.append((filename, data))
        if not files:
            h._error(400, "未收到文件（multipart 字段 file）", "INVALID_PARAM")
            return
        out = []
        for filename, data in files:
            ing = file_ingest.ingest_file(data, filename, thread_id)
            out.append({"id": ing.id, "name": ing.name, "size": ing.size,
                        "kind": ing.kind, "mime": ing.mime, "path": ing.path,
                        "preview": ing.preview, "note": ing.note})
        h._success({"ok": True, "files": out})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"上传失败：{exc}", "INTERNAL_ERROR")
