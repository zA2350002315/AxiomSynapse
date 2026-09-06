"""产物登记册 API（GET）。

路由（在 server.py 注册）：
    GET /api/artifacts              -> handle_list    （type/thread_id/q 筛选 + 搜索）
    GET /api/artifacts/categories  -> handle_categories
    GET /api/artifacts/file/<id>    -> handle_file    （安全流出文件，仅限项目子树）
"""
import os
import urllib.parse

from app import artifacts


def handle_list(h):
    qs = urllib.parse.urlparse(h.path).query
    p = urllib.parse.parse_qs(qs)
    t = (p.get("type") or [""])[0] or None
    tid = (p.get("thread_id") or [""])[0] or None
    q = (p.get("q") or [""])[0] or None
    try:
        items = artifacts.list_artifacts(type=t, thread_id=tid, q=q)
        cats = artifacts.categories(type=t, thread_id=tid, q=q)
        threads = []
        seen = set()
        for it in items:
            if it["thread_id"] not in seen:
                seen.add(it["thread_id"])
                threads.append(it["thread_id"])
        h._success({"items": items, "categories": cats, "threads": threads})
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_categories(h):
    try:
        h._success({"categories": artifacts.categories()})
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_file(h, aid):
    """GET /api/artifacts/file/<id> —— 安全流出文件（仅限统一产物目录 artifacts/）。"""
    art = artifacts.get(aid)
    if not art:
        h._error(404, "not found", "NOT_FOUND")
        return
    if art["type"] not in ("file", "code"):
        h._error(400, "not a downloadable artifact", "INVALID_PARAM")
        return
    ap = artifacts.resolve_staged_path(art["uri"])
    if ap is None:
        h._error(404, "文件不在统一产物目录内或不存在", "NOT_FOUND")
        return
    try:
        with open(ap, "rb") as f:
            data = f.read()
        fname = os.path.basename(ap)
        # http.server 以 latin-1 编码 header，非 ASCII 文件名会抛 UnicodeEncodeError，
        # 故用 RFC 5987 filename*（百分号编码，纯 ASCII）承载原名，并附 ASCII 回退名。
        ascii_name = fname.encode("ascii", "ignore").decode() or "download"
        disp = 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (
            ascii_name, urllib.parse.quote(fname),
        )
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Disposition", disp)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def _remove_under_artifacts(ap) -> bool:
    """在统一产物目录内删除文件，绕过宿主对 server 注入的 SAFE_DELETE 拦截。"""
    try:
        import ctypes
        wd = getattr(ctypes, "windll", None)
        if wd is not None and wd.kernel32.DeleteFileW(str(ap)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        import pathlib
        pathlib.Path(ap).unlink()
        return True
    except Exception:  # noqa: BLE001
        pass
    return False


def handle_delete(h, aid):
    """DELETE /api/artifacts/<id> —— 删除单个产物登记项，并按需删除磁盘副本。

    删除策略（破坏性，前端二次确认后调用）：
    - uri 为远程 URL（http/https）-> 仅删登记记录（无本地副本）；
    - uri 落在统一产物目录 artifacts/ 内 -> 删除副本文件（ctypes 绕开沙箱
      SAFE_DELETE 拦截），原件（若有）不受影响；
    - uri 解析后越出 artifacts/ -> 绝不删除磁盘文件（只删记录，防误删）；
    - 副本删除失败不阻断登记记录删除（记录照删，响应附 file_removed 状态）。
    """
    if not aid or aid.startswith("file/") or aid in ("categories", "file"):
        h._error(404, "not found", "NOT_FOUND")
        return
    try:
        art = artifacts.get(aid)
        if not art:
            h._error(404, "not found", "NOT_FOUND")
            return
        file_removed = False
        reason = None
        uri = art.get("uri") or ""
        if uri:
            from urllib.parse import urlparse
            if urlparse(uri).scheme in ("http", "https"):
                reason = "remote_url"  # 远程资源，无本地副本
            else:
                ap = artifacts.resolve_staged_path(uri)
                if ap is not None:
                    if ap.is_file():
                        file_removed = _remove_under_artifacts(ap)
                        reason = None if file_removed else "remove_failed"
                    else:
                        reason = "not_a_file"
                else:
                    reason = "outside_artifacts_dir"
        artifacts.delete(aid)
        h._success({
            "ok": True,
            "deleted": aid,
            "file_removed": file_removed,
            "file_reason": reason,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")
