"""app/plugins/manager.py — 插件管理器。

提供插件的安装、卸载、启用、禁用、更新功能。
"""
from __future__ import annotations

import importlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.plugins.manifest import PluginManifest


@dataclass
class PluginInstance:
    """已加载的插件实例。"""
    manifest: PluginManifest
    module: Any = None
    config: Dict[str, Any] = field(default_factory=dict)
    loaded: bool = False
    error: Optional[str] = None


class PluginManager:
    """插件管理器。

    管理插件的生命周期：发现、加载、启用、禁用、卸载。
    """

    def __init__(self, plugins_dir: Optional[str] = None):
        """初始化插件管理器。

        Args:
            plugins_dir: 插件目录
        """
        self.plugins_dir = Path(plugins_dir) if plugins_dir else None
        self._plugins: Dict[str, PluginInstance] = {}
        self._registry: Any = None  # 工具注册表引用

        if self.plugins_dir:
            self.plugins_dir.mkdir(parents=True, exist_ok=True)

    def set_registry(self, registry: Any):
        """设置工具注册表（用于注册插件提供的工具）。"""
        self._registry = registry

    def discover(self) -> List[PluginManifest]:
        """发现插件目录中的所有插件。

        Returns:
            插件清单列表
        """
        if not self.plugins_dir:
            return []

        manifests = []
        for plugin_dir in self.plugins_dir.iterdir():
            if plugin_dir.is_dir():
                manifest_file = plugin_dir / "manifest.json"
                if manifest_file.exists():
                    try:
                        data = json.loads(manifest_file.read_text(encoding="utf-8"))
                        manifest = PluginManifest.from_dict(data)
                        manifests.append(manifest)
                    except Exception as exc:
                        print(f"加载插件清单失败 {plugin_dir.name}: {exc}")

        return manifests

    def install(self, manifest: PluginManifest, plugin_dir: Optional[str] = None) -> bool:
        """安装插件。

        Args:
            manifest: 插件清单
            plugin_dir: 插件代码目录

        Returns:
            是否安装成功
        """
        # 验证清单
        errors = manifest.validate()
        if errors:
            print(f"插件清单验证失败: {errors}")
            return False

        # 检查依赖
        for dep in manifest.plugin_dependencies:
            if dep not in self._plugins:
                print(f"缺少插件依赖: {dep}")
                return False

        # 如果指定了插件目录，复制到插件目录
        if plugin_dir and self.plugins_dir:
            import shutil
            import tempfile
            from app.safe_paths import child_path
            target_dir = child_path(self.plugins_dir, manifest.name)
            if Path(plugin_dir).resolve() != target_dir.resolve():
                # Copy completely before replacing an installed plugin.
                with tempfile.TemporaryDirectory(dir=self.plugins_dir) as tmp:
                    staged = Path(tmp) / "new"
                    backup = Path(tmp) / "old"
                    shutil.copytree(plugin_dir, staged)
                    if target_dir.exists():
                        target_dir.rename(backup)
                    try:
                        staged.rename(target_dir)
                    except BaseException:
                        if backup.exists():
                            backup.rename(target_dir)
                        raise

        # 创建插件实例
        instance = PluginInstance(
            manifest=manifest,
            config=dict(manifest.default_config),
        )
        self._plugins[manifest.name] = instance

        # 如果启用，加载插件
        if manifest.enabled:
            self.load(manifest.name)

        return True

    def install_from_dir(self, source_dir: str) -> Optional[str]:
        """从本地目录安装插件。

        Args:
            source_dir: 插件源目录（包含 manifest.json）

        Returns:
            插件名称，失败返回 None
        """
        from pathlib import Path
        import json as _json

        src = Path(source_dir)
        manifest_path = src / "manifest.json"
        if not manifest_path.exists():
            print(f"插件清单不存在: {manifest_path}")
            return None

        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest_data = _json.load(f)
            manifest = PluginManifest(**manifest_data)
        except Exception as exc:
            print(f"解析插件清单失败: {exc}")
            return None

        if self.install(manifest, plugin_dir=str(src)):
            return manifest.name
        return None

    def install_from_url(self, url: str) -> Optional[str]:
        """从 URL 安装插件（下载 zip 并解压）。

        Args:
            url: 插件 zip 包 URL

        Returns:
            插件名称，失败返回 None
        """
        import tempfile
        import zipfile
        import urllib.request
        from pathlib import Path

        try:
            # 下载 zip
            with tempfile.TemporaryDirectory() as tmpdir:
                zip_path = Path(tmpdir) / "plugin.zip"
                urllib.request.urlretrieve(url, zip_path)

                # 解压
                extract_dir = Path(tmpdir) / "extracted"
                extract_dir.mkdir(exist_ok=True)
                with zipfile.ZipFile(zip_path, "r") as zf:
                    zf.extractall(extract_dir)

                # 查找 manifest.json（可能在子目录中）
                manifest_paths = list(extract_dir.rglob("manifest.json"))
                if not manifest_paths:
                    print("未找到 manifest.json")
                    return None

                plugin_dir = manifest_paths[0].parent
                return self.install_from_dir(str(plugin_dir))
        except Exception as exc:
            print(f"从 URL 安装插件失败: {exc}")
            return None

    def update_plugin(self, plugin_name: str, source_dir: Optional[str] = None, url: Optional[str] = None) -> bool:
        """更新已有插件。

        先卸载旧插件，再安装新版本。

        Args:
            plugin_name: 插件名称
            source_dir: 新插件源目录（与 url 二选一）
            url: 新插件 URL（与 source_dir 二选一）

        Returns:
            是否更新成功
        """
        if plugin_name not in self._plugins:
            print(f"插件不存在: {plugin_name}")
            return False


        # 安装新版本
        if source_dir:
            new_name = self.install_from_dir(source_dir)
        elif url:
            new_name = self.install_from_url(url)
        else:
            print("必须提供 source_dir 或 url")
            return False

        return new_name is not None

    def load(self, plugin_name: str) -> bool:
        """加载插件。

        Args:
            plugin_name: 插件名称

        Returns:
            是否加载成功
        """
        instance = self._plugins.get(plugin_name)
        if instance is None:
            print(f"插件不存在: {plugin_name}")
            return False

        if instance.loaded:
            return True

        try:
            # 导入插件模块
            if self.plugins_dir:
                plugin_path = str(self.plugins_dir / plugin_name)
                if plugin_path not in sys.path:
                    sys.path.insert(0, plugin_path)

            module = importlib.import_module(instance.manifest.entry_point)
            instance.module = module
            instance.loaded = True
            instance.error = None

            # 如果插件提供了注册函数，调用它
            if hasattr(module, "register") and self._registry:
                register_func = getattr(module, "register")
                if callable(register_func):
                    register_func(self._registry, instance.config)

            return True

        except Exception as exc:
            instance.error = str(exc)
            print(f"加载插件失败 {plugin_name}: {exc}")
            return False

    def unload(self, plugin_name: str) -> bool:
        """卸载插件。"""
        instance = self._plugins.get(plugin_name)
        if instance is None:
            return False

        # 如果插件提供了卸载函数，调用它
        if instance.module and hasattr(instance.module, "unregister"):
            try:
                unregister_func = getattr(instance.module, "unregister")
                if callable(unregister_func) and self._registry:
                    unregister_func(self._registry)
            except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning("操作失败: %s", e)

        instance.module = None
        instance.loaded = False
        return True

    def enable(self, plugin_name: str) -> bool:
        """启用插件。"""
        instance = self._plugins.get(plugin_name)
        if instance is None:
            return False
        instance.manifest.enabled = True
        return self.load(plugin_name)

    def disable(self, plugin_name: str) -> bool:
        """禁用插件。"""
        instance = self._plugins.get(plugin_name)
        if instance is None:
            return False
        instance.manifest.enabled = False
        return self.unload(plugin_name)

    def uninstall(self, plugin_name: str) -> bool:
        """卸载插件（删除文件）。"""
        instance = self._plugins.get(plugin_name)
        if instance is None:
            return False

        # 先卸载
        self.unload(plugin_name)

        # 删除目录
        if self.plugins_dir:
            from app.safe_paths import child_path
            plugin_dir = child_path(self.plugins_dir, plugin_name)
            if plugin_dir.exists():
                import shutil
                shutil.rmtree(plugin_dir)

        del self._plugins[plugin_name]
        return True

    def get_plugin(self, plugin_name: str) -> Optional[PluginInstance]:
        """获取插件实例。"""
        return self._plugins.get(plugin_name)

    def list_plugins(self, include_disabled: bool = True) -> List[PluginInstance]:
        """列出所有插件。"""
        plugins = list(self._plugins.values())
        if not include_disabled:
            plugins = [p for p in plugins if p.manifest.enabled]
        return plugins

    def get_config(self, plugin_name: str) -> Dict[str, Any]:
        """获取插件配置。"""
        instance = self._plugins.get(plugin_name)
        return instance.config if instance else {}

    def update_config(self, plugin_name: str, config: Dict[str, Any]) -> bool:
        """更新插件配置。"""
        instance = self._plugins.get(plugin_name)
        if instance is None:
            return False
        instance.config.update(config)
        # 如果插件已加载，重新加载
        if instance.loaded:
            self.unload(plugin_name)
            self.load(plugin_name)
        return True


# 全局实例
_plugin_manager: Optional[PluginManager] = None


def get_plugin_manager(plugins_dir: Optional[str] = None) -> PluginManager:
    """获取全局插件管理器。"""
    global _plugin_manager
    if _plugin_manager is None:
        _plugin_manager = PluginManager(plugins_dir=plugins_dir)
    return _plugin_manager
