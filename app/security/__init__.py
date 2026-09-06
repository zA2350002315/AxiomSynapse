"""app/security — 安全与合规模块。

提供 RBAC、API Key 管理、内容安全、审计日志等企业级安全功能。
"""
from app.security.rbac import RBACManager, Role, User, Permission, get_rbac_manager
from app.security.api_keys import APIKeyManager, APIKey, get_api_key_manager
from app.security.content_security import (
    ContentSecurityChecker,
    PIIDetector,
    SensitiveWordFilter,
    SecurityCheckResult,
    get_content_security_checker,
)
from app.security.audit_log import AuditLogger, AuditEntry, get_audit_logger

__all__ = [
    # RBAC
    "RBACManager",
    "Role",
    "User",
    "Permission",
    "get_rbac_manager",
    # API Key
    "APIKeyManager",
    "APIKey",
    "get_api_key_manager",
    # 内容安全
    "ContentSecurityChecker",
    "PIIDetector",
    "SensitiveWordFilter",
    "SecurityCheckResult",
    "get_content_security_checker",
    # 审计日志
    "AuditLogger",
    "AuditEntry",
    "get_audit_logger",
]
