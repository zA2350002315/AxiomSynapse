# -*- coding: utf-8 -*-
"""程序物化（Program Materialization）HTTP 路由。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import FileResponse

from app.infra.http_utils import body_json, fail, get_admin_ctx, get_auth_ctx, ok

logger = logging.getLogger("synapse_agent.api_chat")
_API_RUN_TIMEOUT = float(os.environ.get("SA_API_RUN_TIMEOUT", "0")) or None

def _await_engine(coro):
    """经由 app.api.chat（即 app.api_chat）解析 await_engine，兼容测试 monkeypatch。"""
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "await_engine", None) if mod is not None else None
    if fn is None:
        from app.bootstrap import await_engine as fn
    return fn(coro)


async def handle_program(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/program —— 程序注册表 + 路由状态/预览。"""
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    agent = ctx.agent
    thread_id = request.query_params.get("thread_id")
    async def snapshot():
        session = await agent.program_session(thread_id) if thread_id else None
        programs = agent.list_programs()
        out = {"routing_enabled": bool(getattr(agent, "enable_program_routing", False)),
               "routing_env": os.environ.get("SA_PROGRAM_ROUTING", "0"),
               "programs": programs, "count": len(programs), "session": session}
        msg = request.query_params.get("message")
        if msg:
            out["route_preview"] = agent._route_program(msg)
        return out
    try:
        out = await _await_engine(snapshot())
    except sqlite3.Error as exc:
        logger.warning("[program] 读取会话检查点失败: %s", exc)
        return fail(503, "检查点读取失败，请重试", "RECOVERY_LOAD_FAILED")
    session = out["session"]
    download = request.query_params.get("download")
    if download:
        if not session or download not in {a["path"] for a in session["artifacts"]}:
            return fail(404, "文件不属于当前任务的实际产物", "NOT_FOUND")
        from app.program.lifecycle import workspace_file
        try:
            path = workspace_file(download, session["workdir"])
        except ValueError as exc:
            return fail(400, str(exc), "INVALID_PARAM")
        return FileResponse(path, filename=path.name)
    return ok(out)


async def handle_program_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/program —— register/set_routing/route/run/baseline/amortize/produce。"""
    body = await body_json(request)
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    agent = ctx.agent
    action = body.get("action")

    if action in ("save_session", "inspect_artifact"):
        if ctx.user_role != "admin":
            return fail(403, "此操作需要管理员权限", "FORBIDDEN")
        tid = str(body.get("thread_id") or "").strip()
        if not tid:
            return fail(400, "需提供当前会话 thread_id", "INVALID_PARAM")
        running = ctx.running.get(tid)
        if running and not running.done():
            return fail(409, "任务仍在执行，请完成后再检查产物", "THREAD_BUSY")
        try:
            if action == "save_session":
                paths = body.get("artifact_paths")
                expected = body.get("expected_sha256")
                query_digest = body.get("query_sha256")
                app_sha256s = body.get("app_sha256s")
                if (not isinstance(paths, list) or not all(isinstance(p, str) for p in paths)
                        or (expected is not None and not isinstance(expected, dict))
                        or (query_digest is not None and not isinstance(query_digest, str))
                        or (app_sha256s is not None and (not isinstance(app_sha256s, list)
                                                         or not all(isinstance(digest, str) for digest in app_sha256s)))):
                    return fail(400, "产物路径和检查摘要格式无效", "INVALID_PARAM")
                return ok(await _await_engine(agent.save_session_program(tid, paths, expected, query_digest, app_sha256s)))
            view = await _await_engine(agent.program_session(tid))
            raw = body.get("path")
            if not isinstance(raw, str):
                return fail(400, "path 须为文件路径字符串", "INVALID_PARAM")
            if raw not in {a["path"] for a in view["artifacts"]}:
                return fail(404, "未找到本轮实际产物", "NOT_FOUND")
            from app.program.lifecycle import file_digest, workspace_file
            path = workspace_file(raw, view["workdir"])
            def _inspect_artifact():
                try:
                    with path.open(encoding="utf-8-sig") as stream:
                        content = stream.read(12001)
                    binary = "\x00" in content
                except UnicodeDecodeError:
                    content, binary = "", True
                return {"path": str(path), "sha256": file_digest(path),
                        "size": path.stat().st_size,
                        "content": "" if binary else content[:12000], "binary": binary,
                        "truncated": len(content) > 12000}
            return ok(await asyncio.to_thread(_inspect_artifact))
        except (ValueError, OSError) as exc:
            return fail(400, str(exc), "INVALID_PARAM")

    if action == "register":
        src = body.get("artifact") or body.get("path")
        if src is None:
            return fail(400, "register 需提供 artifact(dict) 或 path(str)", "INVALID_PARAM")
        try:
            pid = agent.register_program(src)
        except Exception as exc:  # noqa: BLE001
            return fail(400, f"register 失败：{exc}", "INVALID_PARAM")
        return ok({"id": pid, "routing_enabled": bool(agent.enable_program_routing)})

    if action == "get":
        art = agent._programs.get(body.get("program_id"))
        if art is None:
            return fail(404, "程序未在册", "NOT_FOUND")
        return ok({"id": art.id, "artifact": art.model_dump(mode="json")})

    if action == "delete":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "delete 需提供 program_id", "INVALID_PARAM")
        out = agent.unregister_program(pid)
        return ok(out) if out.get("ok") else fail(404, "未找到", "NOT_FOUND")

    if action == "promote":
        if ctx.user_role != "admin":
            return fail(403, "此操作需要管理员权限", "FORBIDDEN")
        pid = body.get("program_id")
        if not pid:
            return fail(400, "promote 需提供 program_id", "INVALID_PARAM")
        kw = body.get("keywords")
        if kw is not None and not isinstance(kw, list):
            return fail(400, "keywords 须为字符串数组", "INVALID_PARAM")
        cap = body.get("capability")
        if cap is not None and not isinstance(cap, str):
            return fail(400, "capability 须为字符串", "INVALID_PARAM")
        out = agent.promote_program(
            str(pid),
            capability=cap,
            keywords=kw,
            parameterize=bool(body.get("parameterize", False)),
        )
        return ok(out) if out.get("ok") else fail(400, out.get("error", "启用失败"), "INVALID_PARAM")

    if action == "set_enabled":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "set_enabled 需提供 program_id", "INVALID_PARAM")
        out = agent.set_program_enabled(pid, bool(body.get("enabled", False)))
        return ok(out) if out.get("ok") else fail(400, out.get("error", "操作失败"), "INVALID_PARAM")

    if action == "update_match":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "update_match 需提供 program_id", "INVALID_PARAM")
        kw, rx = body.get("keywords"), body.get("regex")
        if kw is not None and not isinstance(kw, list):
            return fail(400, "keywords 须为字符串数组", "INVALID_PARAM")
        if rx is not None and not isinstance(rx, str):
            return fail(400, "regex 须为字符串", "INVALID_PARAM")
        out = agent.update_program_match(pid, keywords=kw, regex=rx)
        return ok(out) if out.get("ok") else fail(404, "未找到", "NOT_FOUND")

    if action == "set_routing":
        now = agent.set_program_routing(bool(body.get("enabled", False)))
        return ok({"enabled": bool(now),
                   "note": "路由前置仅对未运行中的新请求生效"})

    if action == "route":
        try:
            return ok({"program_id": agent._route_program(body.get("message") or "")})
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action in ("run", "baseline"):
        pid = body.get("program_id")
        if not pid:
            return fail(400, f"{action} 需提供 program_id", "INVALID_PARAM")
        arguments = body.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return fail(400, "arguments 须为对象", "INVALID_PARAM")
        coro = (agent.run_program if action == "run" else agent.run_baseline)(
            pid, str(body.get("thread_id") or "default"),
            body.get("message") or "", model=body.get("model"),
            **({"arguments": arguments} if action == "run" else {}))
        try:
            result = await asyncio.wait_for(_await_engine(coro), _API_RUN_TIMEOUT)
            return ok(result)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action == "debug_run":
        art_dict = body.get("artifact")
        if art_dict is None:
            art = agent._programs.get(body.get("program_id"))
            if art is None:
                return fail(404, "程序未在册（也可直接传当前画布 artifact）", "NOT_FOUND")
            art_dict = art.model_dump(mode="json")
        query = body.get("message") or body.get("query") or ""
        try:
            from app.program.debug_run import run_workflow_debug
            result = await asyncio.wait_for(
                _await_engine(run_workflow_debug(agent, art_dict, query,
                                   max_steps=int(body.get("max_steps", _DEFAULT_MAX_STEPS)))),
                _API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
        return ok(result)

    if action == "amortize":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "amortize 需提供 program_id", "INVALID_PARAM")
        try:
            curve = agent.amortize_program(
                pid, runs=int(body.get("runs", 10)),
                compile_cost=int(body.get("compile_cost", 0) or 0),
                loop_per_run=(int(body["loop_per_run"])
                              if body.get("loop_per_run") is not None else None))
            return ok(curve)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action == "produce":
        task = body.get("task") or body.get("message") or ""
        if not task:
            return fail(400, "produce 需提供 task", "INVALID_PARAM")
        try:
            if bool(body.get("run", False)):
                coro = agent.produce_and_run(
                    task, tools=body.get("tools"), model=body.get("model"),
                    run_thread_id=str(body.get("run_thread") or body.get("thread_id") or "default"),
                    run_user_message=body.get("run_message") or task,
                    register=bool(body.get("register", False)))
            else:
                coro = agent.produce_program(
                    task, tools=body.get("tools"), model=body.get("model"),
                    register=bool(body.get("register", False)))
            result = await asyncio.wait_for(_await_engine(coro), _API_RUN_TIMEOUT)
            return ok(result)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    return fail(400, f"未知 action：{action!r}", "INVALID_PARAM")

