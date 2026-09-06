"""app/schema/versioning.py — Schema 版本化与迁移。

支持状态/配置/数据的 Schema 带版本号，支持向后兼容迁移。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class SchemaVersion:
    """Schema 版本。"""
    name: str  # Schema 名称
    version: int  # 版本号
    schema: Dict[str, Any]  # Schema 定义
    description: str = ""


@dataclass
class Migration:
    """数据迁移。"""
    from_version: int
    to_version: int
    migrate_func: Callable[[Dict[str, Any]], Dict[str, Any]]
    description: str = ""


class SchemaVersionManager:
    """Schema 版本管理器。

    管理 Schema 的版本和数据迁移，确保向后兼容。
    """

    def __init__(self):
        self._versions: Dict[str, Dict[int, SchemaVersion]] = {}
        self._migrations: Dict[str, List[Migration]] = {}
        self._current_versions: Dict[str, int] = {}

    def register_schema(
        self,
        name: str,
        version: int,
        schema: Dict[str, Any],
        description: str = "",
        is_current: bool = False,
    ):
        """注册 Schema 版本。

        Args:
            name: Schema 名称
            version: 版本号
            schema: Schema 定义
            description: 描述
            is_current: 是否为当前版本
        """
        if name not in self._versions:
            self._versions[name] = {}

        self._versions[name][version] = SchemaVersion(
            name=name,
            version=version,
            schema=schema,
            description=description,
        )

        if is_current:
            self._current_versions[name] = version

    def register_migration(
        self,
        name: str,
        from_version: int,
        to_version: int,
        migrate_func: Callable[[Dict[str, Any]], Dict[str, Any]],
        description: str = "",
    ):
        """注册数据迁移函数。

        Args:
            name: Schema 名称
            from_version: 源版本
            to_version: 目标版本
            migrate_func: 迁移函数
            description: 描述
        """
        if name not in self._migrations:
            self._migrations[name] = []

        self._migrations[name].append(Migration(
            from_version=from_version,
            to_version=to_version,
            migrate_func=migrate_func,
            description=description,
        ))

    def get_current_version(self, name: str) -> Optional[int]:
        """获取当前版本号。"""
        return self._current_versions.get(name)

    def get_schema(self, name: str, version: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """获取 Schema 定义。

        Args:
            name: Schema 名称
            version: 版本号（None=当前版本）

        Returns:
            Schema 定义
        """
        if version is None:
            version = self.get_current_version(name)
            if version is None:
                return None

        versions = self._versions.get(name, {})
        schema_version = versions.get(version)
        return schema_version.schema if schema_version else None

    def migrate_data(
        self,
        name: str,
        data: Dict[str, Any],
        from_version: int,
        to_version: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """迁移数据到目标版本。

        Args:
            name: Schema 名称
            data: 原始数据
            from_version: 数据的当前版本
            to_version: 目标版本（None=当前版本）

        Returns:
            (迁移后的数据, 最终版本号)
        """
        if to_version is None:
            to_version = self.get_current_version(name)
            if to_version is None:
                return data, from_version

        if from_version == to_version:
            return data, to_version

        # 按版本顺序应用迁移
        migrations = sorted(
            self._migrations.get(name, []),
            key=lambda m: m.from_version,
        )

        current_version = from_version
        current_data = dict(data)

        for migration in migrations:
            if migration.from_version == current_version and migration.to_version <= to_version:
                try:
                    current_data = migration.migrate_func(current_data)
                    current_version = migration.to_version
                except Exception as exc:
                    print(f"数据迁移失败 {name} v{migration.from_version}->v{migration.to_version}: {exc}")
                    return current_data, current_version

                if current_version == to_version:
                    break

        return current_data, current_version

    def add_version_to_data(self, name: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """为数据添加版本号。"""
        version = self.get_current_version(name)
        if version is not None:
            data["_schema_version"] = version
            data["_schema_name"] = name
        return data

    def get_data_version(self, data: Dict[str, Any]) -> Optional[int]:
        """获取数据的 Schema 版本号。"""
        return data.get("_schema_version")

    def list_versions(self, name: str) -> List[int]:
        """列出所有版本。"""
        return sorted(self._versions.get(name, {}).keys())

    def list_migrations(self, name: str) -> List[Migration]:
        """列出所有迁移。"""
        return sorted(
            self._migrations.get(name, []),
            key=lambda m: m.from_version,
        )


# 全局实例
_version_manager: Optional[SchemaVersionManager] = None


def get_schema_version_manager() -> SchemaVersionManager:
    """获取全局 Schema 版本管理器。"""
    global _version_manager
    if _version_manager is None:
        _version_manager = SchemaVersionManager()
    return _version_manager
