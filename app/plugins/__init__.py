"""app/plugins — 插件系统。

提供插件标准、插件管理器、沙箱执行，支持插件生态。
"""
from app.plugins.manifest import PluginManifest
from app.plugins.manager import PluginManager, PluginInstance, get_plugin_manager
from app.plugins.sandbox import PluginSandbox, SandboxConfig

__all__ = [
    # 插件清单
    "PluginManifest",
    # 插件管理器
    "PluginManager",
    "PluginInstance",
    "get_plugin_manager",
    # 沙箱
    "PluginSandbox",
    "SandboxConfig",
]
