"""持久化执行域 HTTP 路由处理器（从 api_system.py 按业务域拆分而来）：任务 / 检查点 / 事件 / 恢复。

两种签名并存（2026-09-11 去 Handler 化试点）：
- ``handle_durable_*(h, ...)``：旧 HandlerAdapter 风格（DEPRECATED，过渡期保留）；
- ``durable_*(request, ctx)``：新纯函数风格，返回 fastapi Response，经 Depends 鉴权注入。
"""
import logging
from urllib.parse import urlparse, parse_qs

from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from app.http_utils import get_auth_ctx
from app.bootstrap import AppContext, await_engine

logger = logging.getLogger("synapse_agent.api_durable")


# ============================================================================
# 新签名（request, ctx）—— 纯函数，直接返回 Response
# ============================================================================

def _ok(data=None, **extra) -> JSONResponse:
    resp = {"ok": True}
    if data is not None:
        resp["data"] = data
    resp.update(extra)
    return JSONResponse(resp)


def _fail(code: int, message: str, error_code: str = "UNKNOWN_ERROR") -> JSONResponse:
    return JSONResponse({"ok": False, "error": message, "error_code": error_code,
                         "message": message}, status_code=code)


async def _body_json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 空/非法 body 统一按 {} 处理
        body = {}
    return body if isinstance(body, dict) else {}


async def durable_list_tasks(request: Request, ctx: AppContext = Depends(get_auth_ctx)):
    """GET /api/durable/tasks —— 列出任务（分页 / 状态过滤 / 搜索）。"""
    from app.durable_execution import get_task_manager, TaskStatus
    q = parse_qs(request.url.query)
    status_str = (q.get("status") or [""])[0]
    try:
        status = TaskStatus(status_str) if status_str else None
        thread_id = (q.get("thread_id") or [""])[0]
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]
        tm = get_task_manager()
        tasks, total = tm.list_tasks(status=status, thread_id=thread_id or None,
                                     page=page, page_size=page_size, q=search,
                                     owner_id=None if ctx.user_role == "admin" else ctx.user_id)
        return _ok({"tasks": [t.to_dict() for t in tasks], "total": total,
                    "page": page, "page_size": page_size,
                    "total_pages": (total + page_size - 1) // page_size})
    except Exception as exc:  # noqa: BLE001
        return _fail(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


async def durable_create_task(request: Request, ctx: AppContext = Depends(get_auth_ctx)):
    """POST /api/durable/tasks —— 创建并提交后台任务。"""
    from app.durable_execution import get_task_executor
    try:
        body = await _body_json(request)
        name = body.get("name", "")
        input_data = body.get("input", {})
        if not name:
            return _fail(400, "缺少 name 字段", "INVALID_PARAM")
        if not isinstance(input_data, dict):
            return _fail(400, "input 必须是对象", "INVALID_PARAM")
        executor = get_task_executor()
        task = await await_engine(executor.submit_task(
            name=name, input_data=input_data,
            thread_id=body.get("thread_id", ""),
            description=body.get("description", ""),
            metadata={**(body.get("metadata") or {}), "auth_role": ctx.user_role, "owner_id": ctx.user_id}))
        return _ok({"task": task.to_dict(), "message": "任务已提交到后台执行"})
    except Exception as exc:  # noqa: BLE001
        return _fail(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


async def durable_recover(request: Request, ctx: AppContext = Depends(get_auth_ctx)):
    """POST /api/durable/recover —— 恢复所有未完成任务。"""
    from app.durable_execution import get_task_executor
    if ctx.user_role != "admin":
        return _fail(403, "此操作需要管理员权限")
    try:
        executor = get_task_executor()
        recovered = await await_engine(executor.recover_on_startup())
        return _ok({"recovered": recovered, "message": f"已恢复 {recovered} 个未完成任务"})
    except Exception as exc:  # noqa: BLE001
        return _fail(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


async def durable_task_route(request: Request, tail: str,
                             ctx: AppContext = Depends(get_auth_ctx)):
    """/api/durable/tasks/{id}[/...] —— 详情 / 检查点 / 事件 / resume / cancel / update / delete。"""
    from app.durable_execution import get_task_manager, get_task_executor
    try:
        parts = [p for p in tail.strip("/").split("/") if p]
        if not parts:
            return _fail(400, "缺少任务 ID", "INVALID_PARAM")
        task_id = parts[0]
        action = parts[1] if len(parts) > 1 else ""
        method = request.method
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task and ctx.user_role != "admin" and task.metadata.get("owner_id") != ctx.user_id:
            return _fail(403, "无权访问该任务")

        if method == "GET":
            if not action:
                task = tm.get_task(task_id)
                if task is None:
                    return _fail(404, f"任务不存在: {task_id}", "NOT_FOUND")
                return _ok({"task": task.to_dict()})
            if action == "checkpoints":
                if tm.get_task(task_id) is None:
                    return _fail(404, f"任务不存在: {task_id}", "NOT_FOUND")
                cps = tm.list_checkpoints(task_id, limit=100)
                return _ok({"checkpoints": [c.to_dict() for c in cps], "count": len(cps)})
            if action == "events":
                if tm.get_task(task_id) is None:
                    return _fail(404, f"任务不存在: {task_id}", "NOT_FOUND")
                evs = tm.list_events(task_id, limit=500)
                return _ok({"events": [e.to_dict() for e in evs], "count": len(evs)})
            return _fail(404, f"未知路径: {tail}", "NOT_FOUND")

        if method == "POST":
            if action == "resume":
                body = await _body_json(request)
                task = await await_engine(get_task_executor().resume_task(task_id, decision=body.get("decision"), note=body.get("note")))
                if task is None:
                    return _fail(400, f"任务无法恢复（不存在或状态不允许）: {task_id}", "INVALID_STATE")
                return _ok({"task": task.to_dict(), "message": "任务已恢复执行"})
            if action == "cancel":
                if not await await_engine(_cancel_task(task_id)):
                    return _fail(400, f"任务无法取消（不存在或已终态）: {task_id}", "INVALID_STATE")
                return _ok({"task_id": task_id, "message": "任务已取消"})
            if action == "update":
                body = await _body_json(request)
                return await _durable_update(tm, task_id, body)
            return _fail(400, "缺少操作", "INVALID_PARAM")

        if method == "DELETE":
            if task and not task.status.is_terminal:
                await await_engine(_cancel_task(task_id))
            if not tm.delete_task(task_id):
                return _fail(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return _ok({"task_id": task_id, "message": "任务已删除"})

        return _fail(405, f"不支持的方法: {method}", "METHOD_NOT_ALLOWED")
    except Exception as exc:  # noqa: BLE001
        return _fail(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


async def _cancel_task(task_id):
    from app.durable_execution import get_task_executor
    return get_task_executor().cancel_task(task_id)


async def _durable_update(tm, task_id: str, body: dict):
    """POST /api/durable/tasks/{id}/update —— 更新任务元数据。"""
    task = tm.get_task(task_id)
    if task is None:
        return _fail(404, f"任务不存在: {task_id}", "NOT_FOUND")
    update_fields = {}
    if "name" in body:
        update_fields["name"] = body["name"]
    if "description" in body:
        update_fields["description"] = body["description"]
    if "metadata" in body and isinstance(body["metadata"], dict):
        existing_meta = task.metadata or {}
        existing_meta.update({k: v for k, v in body["metadata"].items() if k not in ("owner_id", "auth_role", "approval_decision", "approval_note")})
        update_fields["metadata"] = __import__("json").dumps(existing_meta)
    if not update_fields:
        return _fail(400, "没有提供要更新的字段", "INVALID_PARAM")
    tm._update_task(task_id, **update_fields)
    updated = tm.get_task(task_id)
    return _ok({"task": updated.to_dict() if updated else None,
                "updated_fields": list(update_fields.keys())})


# ============================================================================
# 旧 HandlerAdapter 签名（DEPRECATED：路由表已切到新函数，保留一个迭代后删除）
# ============================================================================

# ============================================================================
# Durable Execution（持久化执行）接口
# ============================================================================

def handle_durable_create_task(h, body):
    """POST /api/durable/tasks —— 创建并提交后台任务。

    参数：
    - name: 任务名称（必需）
    - input: 任务输入数据（必需）
    - thread_id: 关联的会话线程 ID（可选）
    - description: 任务描述（可选）
    - metadata: 元数据（可选）
    """
    try:
        from app.durable_execution import get_task_executor
        name = body.get("name", "")
        input_data = body.get("input", {})
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        if not isinstance(input_data, dict):
            h._error(400, "input 必须是对象", "INVALID_PARAM")
            return

        executor = get_task_executor()
        task = h.svc.run_async(executor.submit_task(
            name=name,
            input_data=input_data,
            thread_id=body.get("thread_id", ""),
            description=body.get("description", ""),
            metadata=body.get("metadata"),
        ))
        h._success({"task": task.to_dict(), "message": "任务已提交到后台执行"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_tasks(h):
    """GET /api/durable/tasks —— 列出任务（支持分页、状态过滤、搜索）。

    参数：
    - status: 状态过滤（pending/running/paused/completed/failed/cancelled）
    - thread_id: 线程 ID 过滤
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 20）
    - q: 搜索关键词（匹配名称和描述）
    """
    try:
        from app.durable_execution import get_task_manager, TaskStatus
        q = parse_qs(urlparse(h.path).query)
        status_str = (q.get("status") or [""])[0]
        status = TaskStatus(status_str) if status_str else None
        thread_id = (q.get("thread_id") or [""])[0]
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]

        tm = get_task_manager()
        tasks, total = tm.list_tasks(
            status=status,
            thread_id=thread_id or None,
            page=page,
            page_size=page_size,
            q=search,
        )
        h._success({
            "tasks": [t.to_dict() for t in tasks],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_task_detail(h, task_id: str):
    """GET /api/durable/tasks/{id} —— 获取任务详情。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        h._success({"task": task.to_dict()})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_resume_task(h, task_id: str):
    """POST /api/durable/tasks/{id}/resume —— 恢复暂停或失败的任务。"""
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        task = h.svc.run_async(executor.resume_task(task_id))
        if task is None:
            h._error(400, f"任务无法恢复（不存在或状态不允许）: {task_id}", "INVALID_STATE")
            return
        h._success({"task": task.to_dict(), "message": "任务已恢复执行"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_cancel_task(h, task_id: str):
    """POST /api/durable/tasks/{id}/cancel —— 取消任务。"""
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        success = executor.cancel_task(task_id)
        if not success:
            h._error(400, f"任务无法取消（不存在或已终态）: {task_id}", "INVALID_STATE")
            return
        h._success({"task_id": task_id, "message": "任务已取消"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_delete_task(h, task_id: str):
    """DELETE /api/durable/tasks/{id} —— 删除任务及其检查点和事件。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        success = tm.delete_task(task_id)
        if not success:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        h._success({"task_id": task_id, "message": "任务已删除"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_checkpoints(h, task_id: str):
    """GET /api/durable/tasks/{id}/checkpoints —— 列出任务的检查点。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        checkpoints = tm.list_checkpoints(task_id, limit=100)
        h._success({
            "checkpoints": [c.to_dict() for c in checkpoints],
            "count": len(checkpoints),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_events(h, task_id: str):
    """GET /api/durable/tasks/{id}/events —— 列出任务的执行事件（事件溯源）。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        events = tm.list_events(task_id, limit=500)
        h._success({
            "events": [e.to_dict() for e in events],
            "count": len(events),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_recover(h, body):
    """POST /api/durable/recover —— 恢复所有未完成任务（启动时调用）。

    扫描所有非终态任务，将 RUNNING 状态的任务重置为 PENDING（因为进程重启了），
    然后重新提交执行。
    """
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        recovered = h.svc.run_async(executor.recover_on_startup())
        h._success({"recovered": recovered, "message": f"已恢复 {recovered} 个未完成任务"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_prefix_get(h, remaining: str):
    """GET /api/durable/tasks/{id}/... 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    if len(parts) == 1:
        handle_durable_task_detail(h, task_id)
    elif parts[1] == "checkpoints":
        handle_durable_list_checkpoints(h, task_id)
    elif parts[1] == "events":
        handle_durable_list_events(h, task_id)
    else:
        h._error(404, f"未知路径: {remaining}", "NOT_FOUND")


def handle_durable_prefix_post(h, body, remaining: str):
    """POST /api/durable/tasks/{id}/... 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    if len(parts) < 2:
        h._error(400, "缺少操作", "INVALID_PARAM")
        return
    action = parts[1]
    if action == "resume":
        handle_durable_resume_task(h, task_id)
    elif action == "cancel":
        handle_durable_cancel_task(h, task_id)
    elif action == "update":
        handle_durable_update_task(h, task_id, body or {})
    else:
        h._error(404, f"未知操作: {action}", "NOT_FOUND")


def handle_durable_prefix_delete(h, remaining: str):
    """DELETE /api/durable/tasks/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    handle_durable_delete_task(h, task_id)


def handle_durable_update_task(h, task_id: str, body):
    """PUT /api/durable/tasks/{id} —— 更新任务元数据。

    参数：
    - name: 任务名称（可选）
    - description: 描述（可选）
    - metadata: 元数据（可选，合并更新）
    """
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return

        update_fields = {}
        if "name" in body:
            update_fields["name"] = body["name"]
        if "description" in body:
            update_fields["description"] = body["description"]
        if "metadata" in body and isinstance(body["metadata"], dict):
            existing_meta = task.metadata or {}
            existing_meta.update(body["metadata"])
            update_fields["metadata"] = existing_meta

        if not update_fields:
            h._error(400, "没有提供要更新的字段", "INVALID_PARAM")
            return

        tm._update_task(task_id, **update_fields)
        updated = tm.get_task(task_id)
        h._success({
            "task": updated.to_dict() if updated else None,
            "updated_fields": list(update_fields.keys()),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_prefix_update(h, remaining: str, body):
    """PUT /api/durable/tasks/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    handle_durable_update_task(h, parts[0], body)
