# -*- coding: utf-8 -*-
"""安全合规域 HTTP 路由（原生 FastAPI）：RBAC / API 密钥 / 审计日志。"""
import logging

from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_admin_ctx, ok

logger = logging.getLogger("synapse_agent.api_security")


async def handle_security_rbac(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/security/rbac —— RBAC 角色与权限列表。"""
    try:
        from app.security.rbac import get_rbac_manager
        mgr = get_rbac_manager()
        roles = [{"name": r.name, "permissions": list(r.permissions)}
                 for r in mgr.list_roles()]
        return ok({"roles": roles, "count": len(roles)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_security_api_keys(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/security/api-keys —— API 密钥列表（仅元信息）。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        keys = [k.to_dict() if hasattr(k, "to_dict") else vars(k)
                for k in mgr.list_keys()]
        return ok({"keys": keys, "count": len(keys)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


async def handle_security_api_key_create(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/security/api-keys —— 创建新 API 密钥（明文仅此次返回）。"""
    body = await body_json(request)
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        name = body.get("name", "")
        if not name:
            return fail(400, "缺少 name 字段", "INVALID_PARAM")
        rate_limit = int(body.get("rate_limit", 100))
        daily_limit = int(body.get("daily_limit", 10000))
        key_id, plaintext = mgr.generate_key(
            name=name,
            user_id=body.get("user_id", "default"),
            expires_in_days=body.get("expires_in_days"),
            rate_limit=rate_limit,
            daily_limit=daily_limit,
            metadata=body.get("metadata", {}),
            role=body.get("role", "restricted"),
        )
        key_info = mgr.get_key(key_id)
        return ok({
            "key_id": key_id,
            "plaintext": plaintext,
            "key_info": key_info.to_dict() if hasattr(key_info, "to_dict") else vars(key_info),
            "warning": "明文密钥仅此次返回，请妥善保存，之后无法再次获取",
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


async def handle_security_api_key_delete(request: Request, key_id: str,
                                         ctx=Depends(get_admin_ctx)):
    """DELETE /api/security/api-keys/{id} —— 删除 API 密钥。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        if mgr.delete_key(key_id):
            return ok({"deleted": key_id})
        return fail(404, f"密钥不存在: {key_id}", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


async def handle_security_api_key_rotate(request: Request, key_id: str,
                                         ctx=Depends(get_admin_ctx)):
    """POST /api/security/api-keys/{id}/rotate —— 轮换 API 密钥。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        result = mgr.rotate_key(key_id)
        if result is None:
            return fail(404, f"密钥不存在: {key_id}", "NOT_FOUND")
        new_key_id, new_plaintext = result
        new_key_info = mgr.get_key(new_key_id)
        return ok({
            "old_key_id": key_id,
            "new_key_id": new_key_id,
            "new_plaintext": new_plaintext,
            "new_key_info": new_key_info.to_dict() if hasattr(new_key_info, "to_dict") else vars(new_key_info),
            "warning": "旧密钥已撤销，新明文密钥仅此次返回，请妥善保存",
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


async def handle_security_api_key_update(request: Request, key_id: str,
                                         ctx=Depends(get_admin_ctx)):
    """PUT /api/security/api-keys/{id} —— 更新 API 密钥元数据。"""
    body = await body_json(request)
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        update_fields = {}
        if "name" in body:
            update_fields["name"] = body["name"]
        if "rate_limit" in body:
            update_fields["rate_limit"] = int(body["rate_limit"])
        if "daily_limit" in body:
            update_fields["daily_limit"] = int(body["daily_limit"])
        if "metadata" in body:
            update_fields["metadata"] = body["metadata"]
        if "role" in body:
            _role = body["role"]
            if _role in ("restricted", "admin"):
                update_fields["role"] = _role
        if not update_fields:
            return fail(400, "没有提供要更新的字段", "INVALID_PARAM")
        updated = mgr.update_key(key_id, **update_fields)
        if updated is None:
            return fail(404, f"密钥不存在: {key_id}", "NOT_FOUND")
        return ok({
            "key": updated.to_dict() if hasattr(updated, "to_dict") else vars(updated),
            "updated_fields": list(update_fields.keys()),
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


async def handle_security_audit(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/security/audit —— 审计日志查询（分页、搜索）。"""
    try:
        from app.security.audit_log import get_audit_logger
        page = max(1, int(request.query_params.get("page", "1")))
        page_size = min(500, max(1, int(request.query_params.get("page_size", "50"))))
        search = request.query_params.get("q", "").lower()
        audit = get_audit_logger()
        logs = [entry.to_dict() for entry in audit.query(limit=10000)]
        if search:
            logs = [log for log in logs if search in str(log).lower()]
        total = len(logs)
        start = (page - 1) * page_size
        page_logs = logs[start:start + page_size]
        return ok({
            "logs": page_logs,
            "count": len(page_logs),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_security_audit_cleanup(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/security/audit/cleanup —— 清理旧审计日志。"""
    body = await body_json(request)
    try:
        from app.security.audit_log import get_audit_logger
        audit = get_audit_logger()
        clear_all = bool(body.get("clear_all", False))
        if clear_all:
            deleted = audit.clear_all()
            return ok({"deleted": deleted, "clear_all": True,
                       "message": f"已清空所有 {deleted} 条审计日志"})
        days = int(body.get("days", 30))
        deleted = audit.cleanup(days=days)
        return ok({"deleted": deleted, "days": days,
                   "message": f"已清理 {deleted} 条 {days} 天前的审计日志"})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")
