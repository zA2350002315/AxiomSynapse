"""time-tools 示例插件。

提供时间和日期相关工具，演示插件系统的基本用法。
"""
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict


def get_current_time(timezone_offset: int = 8) -> Dict[str, Any]:
    """获取当前时间。

    Args:
        timezone_offset: 时区偏移量（小时），默认 8（东八区/北京时间）

    Returns:
        当前时间信息字典
    """
    tz = timezone(timedelta(hours=timezone_offset))
    now = datetime.now(tz)
    return {
        "timestamp": int(time.time()),
        "iso_format": now.isoformat(),
        "formatted": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "weekday": now.strftime("%A"),
        "timezone": f"UTC{timezone_offset:+d}",
    }


def calculate_duration(start_timestamp: int, end_timestamp: int) -> Dict[str, Any]:
    """计算两个时间戳之间的持续时间。

    Args:
        start_timestamp: 开始时间戳（秒）
        end_timestamp: 结束时间戳（秒）

    Returns:
        持续时间信息字典
    """
    duration = max(0, end_timestamp - start_timestamp)
    hours = duration // 3600
    minutes = (duration % 3600) // 60
    seconds = duration % 60
    return {
        "duration_seconds": duration,
        "duration_minutes": round(duration / 60, 2),
        "duration_hours": round(duration / 3600, 2),
        "formatted": f"{hours}小时{minutes}分{seconds}秒",
    }


def register(registry, config=None):
    """注册插件工具到工具注册表。

    Args:
        registry: 工具注册表
        config: 插件配置
    """
    registry.register(
        get_current_time,
        name="time_tools_current",
        description="获取当前时间。参数：timezone_offset（可选，时区偏移小时数，默认8=北京时间）。返回时间信息字典。",
    )
    registry.register(
        calculate_duration,
        name="time_tools_duration",
        description="计算两个时间戳之间的持续时间。参数：start_timestamp（开始时间戳秒）、end_timestamp（结束时间戳秒）。返回持续时间字典。",
    )
    print("[time-tools] 插件已注册 2 个工具")
