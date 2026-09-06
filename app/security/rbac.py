"""app/security/rbac.py — 基于角色的访问控制（RBAC）。

提供角色、权限、资源的管理和访问控制。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class Permission:
    """权限定义。"""
    name: str  # 格式：resource:action，如 "tool:execute"
    description: str = ""

    def __hash__(self):
        return hash(self.name)


@dataclass
class Role:
    """角色定义。"""
    name: str
    permissions: Set[str] = field(default_factory=set)
    description: str = ""

    def add_permission(self, permission: str) -> None:
        """添加权限。"""
        self.permissions.add(permission)

    def remove_permission(self, permission: str) -> None:
        """移除权限。"""
        self.permissions.discard(permission)

    def has_permission(self, permission: str) -> bool:
        """检查是否有权限。"""
        # 支持通配符，如 "tool:*" 匹配所有 tool 权限
        if permission in self.permissions:
            return True
        for perm in self.permissions:
            if perm.endswith(":*"):
                prefix = perm[:-1]
                if permission.startswith(prefix):
                    return True
        return False


@dataclass
class User:
    """用户定义。"""
    user_id: str
    roles: Set[str] = field(default_factory=set)
    permissions: Set[str] = field(default_factory=set)  # 额外的直接权限
    metadata: Dict[str, Any] = field(default_factory=dict)

    def add_role(self, role: str) -> None:
        self.roles.add(role)

    def remove_role(self, role: str) -> None:
        self.roles.discard(role)


class RBACManager:
    """RBAC 管理器。"""

    def __init__(self):
        self._roles: Dict[str, Role] = {}
        self._users: Dict[str, User] = {}
        self._init_default_roles()

    def _init_default_roles(self):
        """初始化默认角色。"""
        # 管理员：所有权限
        admin = Role(name="admin", description="管理员，拥有所有权限")
        admin.add_permission("*:*")
        self._roles["admin"] = admin

        # 普通用户：基础权限
        user = Role(name="user", description="普通用户")
        user.add_permission("chat:read")
        user.add_permission("chat:write")
        user.add_permission("tool:read")
        user.add_permission("memory:read")
        user.add_permission("memory:write")
        self._roles["user"] = user

        # 只读用户
        viewer = Role(name="viewer", description="只读用户")
        viewer.add_permission("chat:read")
        viewer.add_permission("tool:read")
        viewer.add_permission("memory:read")
        self._roles["viewer"] = viewer

    def create_role(self, name: str, permissions: Optional[List[str]] = None, description: str = "") -> Role:
        """创建角色。"""
        role = Role(name=name, permissions=set(permissions or []), description=description)
        self._roles[name] = role
        return role

    def get_role(self, name: str) -> Optional[Role]:
        """获取角色。"""
        return self._roles.get(name)

    def delete_role(self, name: str) -> bool:
        """删除角色。"""
        if name in self._roles:
            del self._roles[name]
            return True
        return False

    def create_user(self, user_id: str, roles: Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = None) -> User:
        """创建用户。"""
        user = User(
            user_id=user_id,
            roles=set(roles or []),
            metadata=metadata or {},
        )
        self._users[user_id] = user
        return user

    def get_user(self, user_id: str) -> Optional[User]:
        """获取用户。"""
        return self._users.get(user_id)

    def assign_role(self, user_id: str, role_name: str) -> bool:
        """为用户分配角色。"""
        user = self._users.get(user_id)
        if user and role_name in self._roles:
            user.add_role(role_name)
            return True
        return False

    def check_permission(self, user_id: str, permission: str) -> bool:
        """检查用户是否有权限。

        Args:
            user_id: 用户 ID
            permission: 权限（格式：resource:action）

        Returns:
            是否有权限
        """
        user = self._users.get(user_id)
        if user is None:
            return False

        # 检查直接权限
        if permission in user.permissions:
            return True

        # 检查角色权限
        for role_name in user.roles:
            role = self._roles.get(role_name)
            if role and role.has_permission(permission):
                return True

        return False

    def get_user_permissions(self, user_id: str) -> Set[str]:
        """获取用户的所有权限。"""
        user = self._users.get(user_id)
        if user is None:
            return set()

        permissions = set(user.permissions)
        for role_name in user.roles:
            role = self._roles.get(role_name)
            if role:
                permissions.update(role.permissions)

        return permissions

    def list_roles(self) -> List[Role]:
        """列出所有角色。"""
        return list(self._roles.values())

    def list_users(self) -> List[User]:
        """列出所有用户。"""
        return list(self._users.values())


# 全局实例
_rbac_manager: Optional[RBACManager] = None


def get_rbac_manager() -> RBACManager:
    """获取全局 RBAC 管理器。"""
    global _rbac_manager
    if _rbac_manager is None:
        _rbac_manager = RBACManager()
    return _rbac_manager
