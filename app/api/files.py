# -*- coding: utf-8 -*-
"""文件 / 工作目录 / 上传 域 HTTP 路由（原生 FastAPI）。"""
import asyncio
import os
from pathlib import Path

from fastapi import Depends, Request

from app.infra.http_utils import fail, get_auth_ctx, ok


async def handle_browse(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/browse?path=... —— 目录浏览器（盘符 / 子目录 / 上级）。"""
    raw = request.query_params.get("path", "").strip().strip('"').strip("'")
    def _browse():
        try:
            if not raw:
                if os.name == "nt":
                    roots = [f"{d}:\\" for d in "CDEFGH" if Path(f"{d}:\\").exists()]
                else:
                    roots = ["/"]
                return ok({"path": "", "parent": None, "dirs": roots, "is_root": True})
            p = Path(raw).expanduser()
            if not p.is_dir():
                return fail(404, f"目录不存在或不可访问：{raw}", "NOT_FOUND")
            dirs = sorted(
                (str(d) for d in p.iterdir() if d.is_dir() and not d.name.startswith("$")),
                key=lambda s: s.lower(),
            )
            parent = str(p.parent) if p.parent != p else None
            return ok({"path": str(p), "parent": parent, "dirs": dirs[:300],
                       "is_root": False})
        except PermissionError:
            return fail(403, "无权限访问该目录", "FORBIDDEN")
        except OSError as exc:
            return fail(500, f"读取目录失败：{exc}", "INTERNAL_ERROR")
    return await asyncio.to_thread(_browse)


async def handle_browse_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/browse —— {action:"mkdir", path} 新建文件夹。"""
    from app.infra.http_utils import body_json
    body = await body_json(request)
    act = body.get("action")
    if act == "mkdir":
        target = str(body.get("path") or "").strip()
        if not target:
            return fail(400, "缺少 path", "INVALID_PARAM")
        try:
            p = Path(target).expanduser()
            await asyncio.to_thread(p.mkdir, parents=True, exist_ok=True)
            return ok({"ok": True, "path": str(p)})
        except OSError as exc:
            return fail(500, f"创建失败：{exc}", "INTERNAL_ERROR")
    return fail(400, "未知操作（仅支持 mkdir）", "INVALID_PARAM")


async def handle_upload(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/upload（multipart/form-data: file + thread_id）—— 保存到工作目录 + 提取预览。"""
    from app.services import file_ingest
    try:
        form = await request.form()
        thread_id = (form.get("thread_id") or "default").strip()[:64]
        uploads = [f for f in form.multi() if f.filename] if hasattr(form, "multi") \
            else [v for v in form.values() if getattr(v, "filename", None)]
        if not uploads:
            return fail(400, "未收到文件（multipart 字段 file）", "INVALID_PARAM")
        out = []
        for up in uploads:
            data = await up.read()
            if not data:
                continue
            if len(data) > file_ingest.MAX_BYTES:
                return fail(400,
                            f"超过 {file_ingest.MAX_BYTES // 1024 // 1024}MB 上限",
                            "INVALID_PARAM")
            # 路径遍历防护：只取文件名部分
            safe_name = Path(up.filename).name if up.filename else "uploaded_file"
            ing = await asyncio.to_thread(file_ingest.ingest_file,
                                          data, safe_name, thread_id)
            out.append({"id": ing.id, "name": ing.name, "size": ing.size,
                        "kind": ing.kind, "mime": ing.mime, "path": ing.path,
                        "preview": ing.preview, "note": ing.note})
        if not out:
            return fail(400, "文件内容为空", "INVALID_PARAM")
        return ok({"ok": True, "files": out})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"上传失败：{exc}", "INTERNAL_ERROR")
