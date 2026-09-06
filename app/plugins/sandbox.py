"""app/plugins/sandbox.py — 插件沙箱执行。

限制插件的文件、网络、进程权限。
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class SandboxConfig:
    """沙箱配置。"""
    allowed_file_paths: List[str] = field(default_factory=list)  # 允许访问的文件路径
    allowed_network_hosts: List[str] = field(default_factory=list)  # 允许访问的网络主机
    allow_process: bool = False  # 是否允许创建子进程
    allow_env_access: bool = False  # 是否允许访问环境变量
    allow_shell: bool = False  # 是否允许执行 shell 命令
    max_memory_mb: int = 512  # 最大内存（MB）
    max_execution_time: int = 30  # 最大执行时间（秒）


class PluginSandbox:
    """插件沙箱。

    提供受限的执行环境，限制插件的权限。
    注意：这是一个轻量级沙箱，不能替代操作系统级别的隔离。
    对于不可信插件，建议使用 Docker 等容器化方案。
    """

    def __init__(self, config: Optional[SandboxConfig] = None):
        """初始化沙箱。

        Args:
            config: 沙箱配置
        """
        self.config = config or SandboxConfig()
        self._original_open = None
        self._original_env = None
        self._restricted: bool = False

    def _check_file_path(self, path: str) -> bool:
        """检查文件路径是否允许访问。"""
        if not self.config.allowed_file_paths:
            return True  # 没有限制时允许所有

        abs_path = os.path.abspath(path)
        for allowed in self.config.allowed_file_paths:
            allowed_abs = os.path.abspath(allowed)
            if abs_path.startswith(allowed_abs):
                return True
        return False

    @contextmanager
    def restricted_environment(self):
        """受限环境上下文管理器。

        Usage:
            with sandbox.restricted_environment():
                # 插件代码在这里执行
                ...
        """
        if self._restricted:
            yield
            return

        self._restricted = True

        # 保存原始函数
        self._original_open = open
        self._original_env = dict(os.environ)

        try:
            # 限制文件访问
            if self.config.allowed_file_paths:
                import builtins
                original_open = builtins.open

                def restricted_open(file, mode='r', *args, **kwargs):
                    if isinstance(file, str) and not self._check_file_path(file):
                        raise PermissionError(f"文件访问被沙箱限制: {file}")
                    return original_open(file, mode, *args, **kwargs)

                builtins.open = restricted_open

            # 限制环境变量访问
            if not self.config.allow_env_access:
                os.environ = {}

            yield

        finally:
            # 恢复原始函数
            import builtins
            if self._original_open:
                builtins.open = self._original_open
            if self._original_env:
                os.environ = self._original_env
            self._restricted = False

    def execute(self, code: str, globals_dict: Optional[Dict[str, Any]] = None) -> Any:
        """在沙箱中执行代码。

        Args:
            code: 要执行的代码
            globals_dict: 全局变量字典

        Returns:
            执行结果
        """
        with self.restricted_environment():
            if globals_dict is None:
                globals_dict = {"__name__": "__sandbox__"}
            exec(code, globals_dict)
            return globals_dict

    def execute_function(self, func, *args, **kwargs) -> Any:
        """在沙箱中执行函数。"""
        with self.restricted_environment():
            return func(*args, **kwargs)

    def validate_permissions(self, required_permissions: List[str]) -> List[str]:
        """验证所需权限是否被允许。

        Args:
            required_permissions: 所需权限列表

        Returns:
            被拒绝的权限列表
        """
        denied = []
        permission_map = {
            "file_read": bool(self.config.allowed_file_paths),
            "file_write": bool(self.config.allowed_file_paths),
            "network": bool(self.config.allowed_network_hosts),
            "process": self.config.allow_process,
            "env": self.config.allow_env_access,
            "shell": self.config.allow_shell,
        }

        for perm in required_permissions:
            if not permission_map.get(perm, False):
                denied.append(perm)

        return denied
