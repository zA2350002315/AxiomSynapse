"""会话历史 HTTP 接口。

GET    /api/sessions        -> {"threads": {tid: {title, ts, messages}}}
POST   /api/sessions        -> body {id, title, ts, messages} 落盘（upsert）
DELETE /api/sessions/<tid>  -> 删除

鉴权沿用 server._web_ok：本机 / 真实 IP 自访问免 token，外部需 Bearer。
"""
from __future__ import annotations

from typing import Any, Dict, TYPE_CHECKING

from app.chat_history import delete_thread, list_threads, save_thread

if TYPE_CHECKING:
    from app.legacy_server import Handler


def handle_sessions_list(h: Handler) -> None:
    h._success({"threads": list_threads()})
def handle_session_save(h: Handler, body: Dict[str, Any]) -> None:
    tid = body.get("id")
    if not tid:
        h._error(400, "missing id", "INVALID_PARAM")
        return
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        messages = []
    save_thread(str(tid), str(body.get("title", "新会话")), int(body.get("ts") or 0), messages)
    h._success({"ok": True})
def handle_session_delete(h: Handler, name: str) -> None:
    tid = name.strip("/")
    if not tid:
        h._error(400, "missing id", "INVALID_PARAM")
        return
    delete_thread(tid)
    h._success({"ok": True})