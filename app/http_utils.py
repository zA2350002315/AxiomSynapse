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

def get_auth_ctx(request: Request):
    """FastAPI 依赖：鉴权（本机免 token，外部需 Bearer API Key 或 SA_A2A_TOKEN）+ 注入 AppContext。"""
    from app.bootstrap import get_context

    ctx = get_context()
    ip = request.client.host if request.client else ""
    is_local = ip in ("127.0.0.1", "::1", ctx.host) or (
        ctx.host in ("0.0.0.0", "") and ip in ctx.self_ips)

    auth_header = request.headers.get("Authorization", "")
    bearer_token = ""
    if auth_header.startswith("Bearer "):
        bearer_token = auth_header[7:].strip()

    # API Key 认证（sk- 开头）—— 本机和外部都支持
    api_key_obj = None
    if bearer_token.startswith("sk-"):
        try:
            from app.security.api_keys import get_api_key_manager
            mgr = get_api_key_manager()
            api_key_obj = mgr.validate_key(bearer_token)
        except Exception:
            api_key_obj = None
        if api_key_obj is None:
            raise HTTPException(
                status_code=401,
                detail={"error": "无效或已过期的 API Key",
                        "hint": "请检查 API Key 是否正确、未过期、未超出限额"},
            )
        # 限流接线（2026-09-23）：每分钟滑动窗口。先 check 再 increment。
        # 超限 → 429 + Retry-After（秒级，距下个分钟窗口重置）。
        # 仅对携带有效 API Key 的请求生效；本机无 key 访问不进入此分支（向后兼容）。
        if not api_key_obj.check_rate_limit():
            retry_after = 60 - (int(time.time()) % 60)
            raise HTTPException(
                status_code=429,
                detail={"error": "请求过于频繁，已触发 API Key 限流",
                        "retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after)},
            )
        api_key_obj.increment_usage()
        # 认证成功，注入 API Key 上下文
        ctx.api_key = api_key_obj
        ctx.api_key_id = api_key_obj.key_id
        return ctx

    # 外部访问：需要 SA_A2A_TOKEN（兼容旧认证方式）
    if not is_local:
        tok = ctx.a2a_token
        if tok and bearer_token != tok:
            raise HTTPException(
                status_code=401,
                detail={"error": "缺少或错误的认证凭证",
                        "hint": "外部访问需 Authorization: Bearer <API Key 或 SA_A2A_TOKEN>"},
            )
    return ctx
