"""app/plugins/manifest.py — 插件清单定义。

定义插件的标准 manifest 格式。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PluginManifest:
    """插件清单。

    插件的标准描述文件，包含元数据、依赖、权限和入口信息。
    """
    name: str  # 插件名称（唯一标识）
    version: str  # 语义化版本
    description: str = ""
    author: str = ""
    license: str = "MIT"

    # 入口
    entry_point: str = ""  # 入口模块或函数
    type: str = "tool"  # 插件类型：tool/node/model/rag/orchestration

    # 依赖
    dependencies: List[str] = field(default_factory=list)  # Python 包依赖
    plugin_dependencies: List[str] = field(default_factory=list)  # 其他插件依赖

    # 权限
    permissions: List[str] = field(default_factory=list)  # 所需权限
    # 可选权限：file_read/file_write/network/process/env/shell

    # 配置
    config_schema: Dict[str, Any] = field(default_factory=dict)  # 配置项 JSON Schema
    default_config: Dict[str, Any] = field(default_factory=dict)

    # 元数据
    tags: List[str] = field(default_factory=list)
    homepage: str = ""
    repository: str = ""
    min_version: str = ""  # 最低 AxiomSynapse 版本

    # 状态
    enabled: bool = True
    installed_at: Optional[float] = None
    updated_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "license": self.license,
            "entry_point": self.entry_point,
            "type": self.type,
            "dependencies": self.dependencies,
            "plugin_dependencies": self.plugin_dependencies,
            "permissions": self.permissions,
            "config_schema": self.config_schema,
            "default_config": self.default_config,
            "tags": self.tags,
            "homepage": self.homepage,
            "repository": self.repository,
            "min_version": self.min_version,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PluginManifest":
        """从字典创建。"""
        return cls(
            name=data["name"],
            version=data.get("version", "0.1.0"),
            description=data.get("description", ""),
            author=data.get("author", ""),
            license=data.get("license", "MIT"),
            entry_point=data.get("entry_point", ""),
            type=data.get("type", "tool"),
            dependencies=data.get("dependencies", []),
            plugin_dependencies=data.get("plugin_dependencies", []),
            permissions=data.get("permissions", []),
            config_schema=data.get("config_schema", {}),
            default_config=data.get("default_config", {}),
            tags=data.get("tags", []),
            homepage=data.get("homepage", ""),
            repository=data.get("repository", ""),
            min_version=data.get("min_version", ""),
            enabled=data.get("enabled", True),
        )

    def validate(self) -> List[str]:
        """验证清单。

        Returns:
            错误列表（空列表表示验证通过）
        """
        errors = []

        if not self.name:
            errors.append("插件名称不能为空")
        else:
            import re
            if self.name in ('.', '..') or self.name.rstrip('. ') != self.name or not re.fullmatch(r'[a-zA-Z0-9._-]+', self.name):
                errors.append(f"插件名称不合法: {self.name}（只能包含字母、数字、点、下划线、连字符）")

        if not self.version:
            errors.append("版本号不能为空")

        if not self.entry_point:
            errors.append("入口点不能为空")

        valid_types = {"tool", "node", "model", "rag", "orchestration", "memory"}
        if self.type not in valid_types:
            errors.append(f"未知的插件类型: {self.type}，可选: {valid_types}")

        valid_permissions = {
            "file_read", "file_write", "network", "process", "env", "shell",
            "database", "memory", "config",
        }
        for perm in self.permissions:
            if perm not in valid_permissions:
                errors.append(f"未知的权限: {perm}")

        return errors
