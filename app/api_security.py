"""安全合规域 HTTP 路由处理器（从 api_system.py 按业务域拆分而来）：RBAC / API 密钥 / 审计日志。"""
import logging
from urllib.parse import urlparse, parse_qs

logger = logging.getLogger("synapse_agent.api_security")


# ============================================================================
# 安全合规接口
# ============================================================================

def handle_security_rbac(h):
    """GET /api/security/rbac —— RBAC 角色与权限列表。"""
    try:
        from app.security.rbac import get_rbac_manager
        mgr = get_rbac_manager()
        roles = [{"name": r.name, "permissions": list(r.permissions)} for r in mgr.list_roles()]
        h._success({"roles": roles, "count": len(roles)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_security_api_keys(h):
    """GET /api/security/api-keys —— API 密钥列表（仅返回元信息，不返回密钥本身）。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        keys = [k.to_dict() if hasattr(k, "to_dict") else vars(k) for k in mgr.list_keys()]
        h._success({"keys": keys, "count": len(keys)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_create(h, body):
    """POST /api/security/api-keys —— 创建新 API 密钥（明文仅此次返回）。

    参数：
    - name: 密钥名称
    - user_id: 用户 ID（默认 "default"）
    - expires_in_days: 过期天数（可选，None=永不过期）
    - rate_limit: 速率限制（默认 100）
    - daily_limit: 日限制（默认 10000）
    - metadata: 元数据（可选）
    """
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        name = body.get("name", "")
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        user_id = body.get("user_id", "default")
        expires_in_days = body.get("expires_in_days")
        rate_limit = int(body.get("rate_limit", 100))
        daily_limit = int(body.get("daily_limit", 10000))
        metadata = body.get("metadata", {})

        key_id, plaintext = mgr.generate_key(
            name=name,
            user_id=user_id,
            expires_in_days=expires_in_days,
            rate_limit=rate_limit,
            daily_limit=daily_limit,
            metadata=metadata,
        )
        key_info = mgr.get_key(key_id)
        h._success({
            "ok": True,
            "key_id": key_id,
            "plaintext": plaintext,  # 明文仅此次返回
            "key_info": key_info.to_dict() if hasattr(key_info, "to_dict") else vars(key_info),
            "warning": "明文密钥仅此次返回，请妥善保存，之后无法再次获取",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_delete(h, key_id):
    """DELETE /api/security/api-keys/{id} —— 删除 API 密钥。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        if mgr.delete_key(key_id):
            h._success({"ok": True, "deleted": key_id})
        else:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_prefix_post(h, body, remaining: str):
    """POST /api/security/api-keys/{id}/rotate|update —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if len(parts) < 2:
        h._error(404, "不支持的操作", "NOT_FOUND")
        return
    key_id = parts[0]
    action = parts[1]
    if action == "rotate":
        handle_security_api_key_rotate(h, key_id)
    elif action == "update":
        handle_security_api_key_update(h, key_id, body or {})
    else:
        h._error(404, f"不支持的操作: {action}", "NOT_FOUND")


def handle_security_api_key_rotate(h, key_id):
    """POST /api/security/api-keys/{id}/rotate —— 轮换 API 密钥（撤销旧密钥，生成新密钥）。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        result = mgr.rotate_key(key_id)
        if result is None:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
            return
        new_key_id, new_plaintext = result
        new_key_info = mgr.get_key(new_key_id)
        h._success({
            "old_key_id": key_id,
            "new_key_id": new_key_id,
            "new_plaintext": new_plaintext,  # 明文仅此次返回
            "new_key_info": new_key_info.to_dict() if hasattr(new_key_info, "to_dict") else vars(new_key_info),
            "warning": "旧密钥已撤销，新明文密钥仅此次返回，请妥善保存",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_update(h, key_id, body):
    """PUT /api/security/api-keys/{id} —— 更新 API 密钥元数据。

    可更新字段：name, rate_limit, daily_limit, metadata
    """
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

        if not update_fields:
            h._error(400, "没有提供要更新的字段", "INVALID_PARAM")
            return

        updated = mgr.update_key(key_id, **update_fields)
        if updated is None:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
            return
        h._success({
            "key": updated.to_dict() if hasattr(updated, "to_dict") else vars(updated),
            "updated_fields": list(update_fields.keys()),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_prefix_update(h, remaining: str, body):
    """PUT /api/security/api-keys/{id} —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少密钥 ID", "INVALID_PARAM")
        return
    handle_security_api_key_update(h, parts[0], body)


def handle_security_audit(h):
    """GET /api/security/audit —— 审计日志查询（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    - limit: 兼容旧参数（默认 50）
    """
    try:
        from app.security.audit_log import AuditLogger
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        limit = int((q.get("limit") or [str(page_size)])[0])
        logger = AuditLogger()
        logs = logger.query(limit=page * page_size)
        # 搜索过滤
        if search:
            logs = [log for log in logs if search in str(log).lower()]
        total = len(logs)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_logs = logs[start:end]
        h._success({
            "logs": page_logs,
            "count": len(page_logs),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_security_audit_cleanup(h, body):
    """POST /api/security/audit/cleanup —— 清理旧审计日志。

    参数：
    - days: 保留天数（默认 30）
    - clear_all: 是否清空所有（默认 false，慎用）
    """
    try:
        from app.security.audit_log import get_audit_logger
        logger = get_audit_logger()
        days = int(body.get("days", 30))
        clear_all = bool(body.get("clear_all", False))

        if clear_all:
            deleted = logger.clear_all()
            h._success({
                "deleted": deleted,
                "clear_all": True,
                "message": f"已清空所有 {deleted} 条审计日志",
            })
        else:
            deleted = logger.cleanup(days=days)
            h._success({
                "deleted": deleted,
                "days": days,
                "message": f"已清理 {deleted} 条 {days} 天前的审计日志",
            })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")
