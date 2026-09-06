"""hello-world 示例插件。

提供问候和自我介绍工具，演示插件系统的基本用法。
"""
from typing import Any, Dict


def say_hello(name: str = "world") -> str:
    """向指定对象打招呼。

    Args:
        name: 打招呼的对象名称，默认 "world"

    Returns:
        问候语
    """
    return f"Hello, {name}! 这是来自 hello-world 插件的问候。"


def plugin_intro() -> Dict[str, Any]:
    """获取插件介绍信息。

    Returns:
        插件介绍字典
    """
    return {
        "name": "hello-world",
        "version": "1.0.0",
        "description": "示例插件：提供问候和自我介绍工具",
        "features": ["say_hello: 打招呼工具", "plugin_intro: 插件自我介绍"],
        "usage": "在对话中直接调用 say_hello 工具即可。",
    }


def register(registry, config=None):
    """注册插件工具到工具注册表。

    Args:
        registry: 工具注册表
        config: 插件配置
    """
    registry.register(
        say_hello,
        name="hello_world_say_hello",
        description="向指定对象打招呼。参数：name（可选，默认 world）。返回问候语。",
    )
    registry.register(
        plugin_intro,
        name="hello_world_intro",
        description="获取 hello-world 插件的介绍信息。无参数。返回插件信息字典。",
    )
    print("[hello-world] 插件已注册 2 个工具")
