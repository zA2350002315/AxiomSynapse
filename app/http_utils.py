# -*- coding: utf-8 -*-
"""原生 FastAPI 公共辅助层（替代旧 Handler / HandlerAdapter）。

提供：
- 统一响应：``ok`` / ``fail``（与旧 ``_success`` / ``_error`` 线格式一致）
- 请求体解析：``body_json``
- 查询参数：``qfirst``
- SSE 帧：``sse_frame``
- 消息扁平化：``flatten_msg``
- 工作目录：``current_workdir`` / ``set_workdir`` / ``persist_env_key``
- 鉴权依赖：``get_auth_ctx``
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("synapse_agent.http_utils")


# ============================================================================
# 统一响应（线格式与旧 _success/_error 完全一致，前端无感）
# ============================================================================

def ok(data: Any = None, request_id: Optional[str] = None, **extra) -> JSONResponse:
    """成功响应：{"ok": true, "data": ...}。"""
    resp: dict = {"ok": True}
    if request_id:
        resp["request_id"] = request_id
    if data is not None:
        resp["data"] = data
    resp.update(extra)
    return _dump(200, resp)


def fail(code: int, message: str, error_code: str = "UNKNOWN_ERROR",
         details: Optional[dict] = None, request_id: Optional[str] = None) -> JSONResponse:
    """失败响应：{"ok": false, "error": ..., "error_code": ...}。"""
    resp: dict = {
        "ok": False,
        "error": message,
        "error_code": error_code,
        "message": message,
    }
    if request_id:
        resp["request_id"] = request_id
    if details:
        resp["details"] = details
    return _dump(code, resp)


def _dump(code: int, resp: dict) -> JSONResponse:
    try:
        return JSONResponse(status_code=code, content=resp)
    except (TypeError, ValueError) as exc:
        logger.info("[http] 序列化失败（已降级）: %s | data=%r", exc, repr(resp)[:300])
        return JSONResponse(
            status_code=500,
            content={"error": "响应序列化失败",
                     "detail": f"{type(exc).__name__}: {exc}"},
        )


# ============================================================================
# 请求体 / 查询参数
# ============================================================================

async def body_json(request: Request, default: Optional[dict] = None) -> dict:
    """读取并解析 JSON 请求体；空体返回 default。"""
    raw = await request.body()
    if not raw:
        return default if default is not None else {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else (default or {})
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"bad request body: {exc}") from exc


def qfirst(request: Request, key: str, default: str = "") -> str:
    """取首个同名查询参数。"""
    return request.query_params.get(key, default)


def qlist(request: Request) -> dict:
    """全量查询参数（多值保留为列表）。"""
    return parse_qs(request.url.query)


# ============================================================================
# SSE 帧
# ============================================================================

def sse_frame(payload: dict) -> bytes:
    """SSE 事件帧：data: {json}\\n\\n。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


# ============================================================================
# 消息扁平化（原 Handler._flatten_msg）
# ============================================================================

def flatten_msg(m: dict) -> str:
    """消息 content：纯字符串 或 OpenAI 风格数组 [{type:text},{type:attachment}] → 文本。"""
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        from app import file_ingest
        parts = []
        for item in c:
            if not isinstance(item, dict):
                continue
            t = item.get("type")
            if t == "text":
                parts.append(str(item.get("text", "")))
            elif t == "attachment":
                att = item.get("file") or {}
                if att:
                    parts.append(file_ingest.attachment_to_prompt(att))
        return "\n".join(parts)
    return ""


# ============================================================================
# 工作目录（原 Handler._current_workdir / _set_workdir / _persist_env_key）
# ============================================================================

def current_workdir() -> str:
    from app import sandbox
    return str(sandbox._workdir())


def persist_env_key(key: str, value: str) -> None:
    """把 KEY=value 写入 .env（存在则替换该行，保持其它内容）。"""
    from app.mcp_servers import ENV_PATH
    lines: list = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    idx = next((i for i, l in enumerate(lines)
                if l.strip().startswith(key + "=")), None)
    new_line = f"{key}={value}"
    if idx is not None:
        lines[idx] = new_line
    else:
        lines.append(new_line)
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_workdir(raw: str) -> Optional[str]:
    """校验并设置工作目录，返回错误信息（None=成功）。

    任意绝对路径（自动创建）；空值恢复默认 <项目>/workspace。同步更新
    MCP_FILESYSTEM_ALLOW_LIST 并运行时重启 filesystem MCP adapter。
    """
    from app import sandbox
    raw = raw.strip().strip('"').strip("'")
    # mojibake 兜底：UTF-8 被误读为 GBK 时转回
    try:
        raw = raw.encode("gbk", errors="strict").decode("utf-8", errors="strict")
    except (UnicodeEncodeError, UnicodeDecodeError, ValueError):
        pass
    if not raw:
        raw = ""
    os.environ["SA_WORKDIR"] = raw
    try:
        p = sandbox._workdir() if not raw else Path(raw).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        workdir_str = str(p)
    except (OSError, ValueError) as exc:
        return f"工作目录不可用：{exc}"

    existing_dirs = [d.strip() for d in
                     os.environ.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";")
                     if d.strip()]
    if workdir_str not in existing_dirs:
        existing_dirs.append(workdir_str)
    new_allow = ";".join(existing_dirs)
    os.environ["MCP_FILESYSTEM_ALLOW_LIST"] = new_allow

    try:
        persist_env_key("SA_WORKDIR", raw)
        persist_env_key("MCP_FILESYSTEM_ALLOW_LIST", new_allow)
    except OSError as exc:
        return f"已即时生效但写入 .env 失败：{exc}"

    # 运行时重启 filesystem MCP adapter
    try:
        from app.bootstrap import AGENT, run_async
        from app.mcp_servers import build_adapters, _mcp_cmd  # noqa: F401
        from app.mcp_adapter import MCPToolAdapter
        try:
            run_async(AGENT.remove_mcp_adapter("filesystem"))
        except Exception:  # noqa: BLE001
            pass
        env = {**os.environ}
        dirs = [d.strip() for d in env.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";")
                if d.strip()]
        existing = [d for d in dirs if Path(d).is_dir()]
        if existing:
            new_adapter = MCPToolAdapter(
                _mcp_cmd("@modelcontextprotocol/server-filesystem", existing),
                name="filesystem",
            )
            run_async(AGENT.add_mcp_adapter(new_adapter))
    except Exception as exc:  # noqa: BLE001
        return f"工作目录已更新，但 filesystem MCP 重启失败（需重启服务）：{exc}"
    return None


# ============================================================================
# 鉴权依赖（原 fastapi_adapter.get_auth_ctx）
# ============================================================================

def authenticate(connection):
    """Resolve one identity for HTTP and WebSocket entry points."""
    import copy
    import hmac
    from app.bootstrap import get_context
    from app.config import get_config

    ctx = copy.copy(get_context())
    ctx.api_key = None
    ctx.api_key_id = None
    ctx.user_id = None
    ctx.user_role = "restricted"
    header = connection.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if connection.scope["type"] == "websocket" and not token:
        token = connection.query_params.get("api_key") or connection.query_params.get("token") or ""
    if token.startswith("sk-"):
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        with mgr._lock:
            key = mgr.validate_key(token)
            if key is None:
                raise HTTPException(401, "无效或已过期的 API Key")
            if not key.check_rate_limit():
                retry = 60 - int(time.time()) % 60
                raise HTTPException(429, "请求过于频繁", headers={"Retry-After": str(retry)})
            key.increment_usage()
        ctx.api_key, ctx.api_key_id = key, key.key_id
        ctx.user_id, ctx.user_role = key.user_id, key.role
    elif token and ctx.a2a_token and hmac.compare_digest(token, ctx.a2a_token):
        ctx.user_id = "a2a"
    elif token:
        from app.security.auth import get_auth_manager
        manager = get_auth_manager()
        payload = manager.verify_token(token)
        user = manager.get_user_by_id(payload.get("sub")) if payload and payload.get("type") == "access" else None
        if user is None or user.disabled:
            raise HTTPException(401, "Token 无效或已过期")
        ctx.user_id = user.user_id
        ctx.user_role = "admin" if user.role == "admin" else "restricted"
    elif (connection.client and connection.client.host in ("127.0.0.1", "::1")) and not get_config().security.enable_auth:
        ctx.user_id, ctx.user_role = "local", "admin"
    else:
        raise HTTPException(401, "缺少或错误的认证凭证")
    return ctx


async def get_auth_ctx(request: Request):
    from app.security.context import execution_owner, execution_role
    ctx = getattr(request.state, "auth_ctx", None)
    if ctx is None:
        ctx = authenticate(request)
        request.state.auth_ctx = ctx
    execution_role.set(ctx.user_role)
    execution_owner.set(ctx.user_id)
    return ctx


async def get_admin_ctx(request: Request):
    ctx = await get_auth_ctx(request)
    if ctx.user_role != "admin":
        raise HTTPException(403, "此操作需要管理员权限")
    return ctx


async def authenticate_websocket(websocket):
    from urllib.parse import urlsplit
    from app.config import get_config
    from app.security.context import execution_owner, execution_role
    origin = websocket.headers.get("origin")
    allowed = get_config().security.cors_origins_list
    # Same-origin remains valid when the UI uses the configured local service port.
    same_origin = False
    if origin:
        parsed = urlsplit(origin)
        same_origin = parsed.scheme in ("http", "https") and parsed.netloc == websocket.headers.get("host")
    if origin and not same_origin and origin not in allowed:
        raise HTTPException(403, "WebSocket Origin 不允许")
    ctx = authenticate(websocket)
    execution_role.set(ctx.user_role)
    execution_owner.set(ctx.user_id)
    return ctx
