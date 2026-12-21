# -*- coding: utf-8 -*-
"""文件 / 工作目录 / 上传 域 HTTP 路由（原生 FastAPI）。"""
import asyncio
import os
from pathlib import Path

from fastapi import Depends, Request

from app.infra.http_utils import fail, get_admin_ctx, get_auth_ctx, ok

async def handle_browse(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/browse?path=... —— 目录浏览器（盘符 / 子目录 / 上级；files=1 时同时返回文件）。"""
    raw = request.query_params.get("path", "").strip().strip('"').strip("'")
    include_files = request.query_params.get("files") == "1"
    def _browse():
        try:
            if not raw and not include_files:
                if os.name == "nt":
                    roots = [f"{d}:\\" for d in "CDEFGH" if Path(f"{d}:\\").exists()]
                else:
                    roots = ["/"]
                return ok({"path": "", "parent": None, "dirs": roots, "files": [], "is_root": True})
            if not raw and include_files:
                from app.infra.sandbox import _workdir
                p = _workdir().resolve()
            else:
                p = Path(raw).expanduser()
            if not p.is_dir():
                return fail(404, f"目录不存在或不可访问：{raw}", "NOT_FOUND")
            dirs = sorted(
                (str(d) for d in p.iterdir() if d.is_dir() and not d.name.startswith("$")),
                key=lambda s: s.lower(),
            )
            files = []
            if include_files:
                for f in sorted((x for x in p.iterdir() if x.is_file()), key=lambda x: x.name.lower())[:300]:
                    try:
                        sz = f.stat().st_size
                    except OSError:
                        sz = 0
                    files.append({"name": f.name, "path": str(f), "size": sz})
            parent = str(p.parent) if p.parent != p else None
            payload = {"path": str(p), "parent": parent, "dirs": dirs[:300], "is_root": False}
            if include_files:
                payload["files"] = files
            return ok(payload)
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


async def handle_file_read(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/file/read?path=... —— 安全读取工作区内文本文件（供右侧面板预览）。"""
    from app.infra.sandbox import _workdir
    raw = request.query_params.get("path", "").strip().strip('"').strip("'")
    if not raw:
        return fail(400, "缺少 path 参数", "INVALID_PARAM")

    def _read():
        root = _workdir().resolve()
        cwd_root = Path.cwd().resolve()
        allowed_roots = [root] if cwd_root == root else [root, cwd_root]
        try:
            if Path(raw).is_absolute():
                target = Path(raw).resolve()
            else:
                target = (root / raw).resolve()
                if not target.exists() and cwd_root != root:
                    alt = (cwd_root / raw).resolve()
                    if alt.exists():
                        target = alt
        except (OSError, ValueError):
            return fail(400, f"路径无效：{raw}", "INVALID_PARAM")
        if not any(target.is_relative_to(r) for r in allowed_roots):
            return fail(403, "仅允许预览当前工作目录内的文件", "FORBIDDEN")
        if target.is_dir():
            return ok({"path": str(target), "name": target.name or str(target),
                       "size": 0, "ext": "", "is_dir": True,
                       "binary": False, "truncated": False, "content": ""})
        if not target.is_file():
            return fail(404, f"文件不存在：{raw}", "NOT_FOUND")
        try:
            size = target.stat().st_size
            raw_bytes = target.read_bytes()[:204801]
            truncated = size > 204800
            if b"\x00" in raw_bytes:
                return ok({"path": str(target), "name": target.name, "size": size,
                           "ext": target.suffix.lstrip(".").lower(), "is_dir": False,
                           "binary": True, "truncated": False, "content": ""})
            text = raw_bytes[:204800].decode("utf-8", errors="replace")
            return ok({"path": str(target), "name": target.name, "size": size,
                       "ext": target.suffix.lstrip(".").lower(), "is_dir": False,
                       "binary": False, "truncated": truncated, "content": text})
        except OSError as exc:
            return fail(500, f"读取文件失败：{exc}", "INTERNAL_ERROR")

    return await asyncio.to_thread(_read)


async def handle_file_write(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/file/write —— 安全写入当前工作区内的文本文件（供右侧 Open File 面板编辑保存）。"""
    from app.infra.http_utils import body_json
    from app.infra.sandbox import _workdir

    body = await body_json(request)
    raw = str(body.get("path") or "").strip().strip('"').strip("'")
    content = body.get("content")
    if not raw or not isinstance(content, str):
        return fail(400, "缺少 path 或 content 参数", "INVALID_PARAM")

    def _write():
        root = _workdir().resolve()
        try:
            target = (root / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
        except (OSError, ValueError):
            return fail(400, f"路径无效：{raw}", "INVALID_PARAM")
        if not target.is_relative_to(root):
            return fail(403, "仅允许写入当前工作目录内的文件", "FORBIDDEN")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8")
            if len(data) > 512000:
                return fail(400, "文件超过 500KB 限制", "INVALID_PARAM")
            target.write_bytes(data)
            return ok({"path": str(target), "name": target.name, "size": len(data)})
        except OSError as exc:
            return fail(500, f"写入文件失败：{exc}", "INTERNAL_ERROR")

    return await asyncio.to_thread(_write)


async def handle_terminal_run(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/terminal/run —— 在当前工作区执行单条命令（右侧终端面板用）。"""
    import subprocess
    import time
    from app.infra.http_utils import body_json
    from app.infra.sandbox import _workdir

    body = await body_json(request)
    command = str(body.get("command") or "").strip()
    if not command:
        return fail(400, "缺少 command 参数", "INVALID_PARAM")
    cwd_raw = str(body.get("cwd") or "").strip()
    root = _workdir().resolve()
    cwd = root
    if cwd_raw:
        try:
            cand = (root / cwd_raw).resolve() if not Path(cwd_raw).is_absolute() else Path(cwd_raw).resolve()
            if cand.is_dir() and cand.is_relative_to(root):
                cwd = cand
        except (OSError, ValueError):
            pass

    def _run():
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                command, shell=True, cwd=str(cwd),
                capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="replace",
            )
            return ok({
                "stdout": (proc.stdout or "")[:40000],
                "stderr": (proc.stderr or "")[:20000],
                "exit_code": proc.returncode,
                "cwd": str(cwd),
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            })
        except subprocess.TimeoutExpired:
            return fail(408, "命令执行超过 30 秒已超时终止", "TIMEOUT")
        except Exception as exc:  # noqa: BLE001
            return fail(500, f"命令执行失败：{exc}", "INTERNAL_ERROR")

    return await asyncio.to_thread(_run)


async def handle_git_diff(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/git/diff —— 读取当前工作区 Git 变更与 Diff（供 Codex 风格 Review 面板用）。"""
    import subprocess
    from app.infra.sandbox import _workdir

    root = _workdir().resolve()

    def _collect():
        def _git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", *args], cwd=str(root),
                capture_output=True, text=True, timeout=15,
                encoding="utf-8", errors="replace",
            )

        check = _git("rev-parse", "--is-inside-work-tree")
        if check.returncode != 0:
            return ok({"is_git": False, "branch": "", "cwd": str(root),
                       "files": [], "total_additions": 0, "total_deletions": 0})

        branch = (_git("branch", "--show-current").stdout or "").strip() or "HEAD"
        status_out = _git("status", "--porcelain=v1", "-uall").stdout or ""
        entries = []
        for raw_line in status_out.splitlines():
            if len(raw_line) < 4:
                continue
            code = raw_line[:2].strip() or "M"
            rel = raw_line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip('"')
            entries.append((code, rel))

        files = []
        total_add = 0
        total_del = 0
        for code, rel in entries[:40]:
            diff_text = ""
            if code == "??":
                target = (root / rel).resolve()
                if target.is_file() and target.is_relative_to(root):
                    try:
                        raw_bytes = target.read_bytes()[:32768]
                        if b"\x00" not in raw_bytes:
                            lines = raw_bytes.decode("utf-8", errors="replace").splitlines()[:200]
                            diff_text = "\n".join([f"@@ -0,0 +1,{len(lines)} @@", *[f"+{ln}" for ln in lines]])
                        else:
                            diff_text = "(binary file)"
                    except OSError:
                        diff_text = ""
            else:
                d1 = _git("diff", "HEAD", "--unified=3", "--", rel)
                diff_text = (d1.stdout or "") if d1.returncode == 0 else (_git("diff", "--unified=3", "--", rel).stdout or "")
                diff_text = diff_text[:48000]

            adds = 0
            dels = 0
            for ln in diff_text.splitlines():
                if ln.startswith("+++") or ln.startswith("---"):
                    continue
                if ln.startswith("+"):
                    adds += 1
                elif ln.startswith("-"):
                    dels += 1
            total_add += adds
            total_del += dels
            files.append({
                "status": code,
                "path": rel,
                "additions": adds,
                "deletions": dels,
                "diff": diff_text,
            })

        return ok({
            "is_git": True,
            "branch": branch,
            "cwd": str(root),
            "files": files,
            "total_additions": total_add,
            "total_deletions": total_del,
        })

    return await asyncio.to_thread(_collect)
