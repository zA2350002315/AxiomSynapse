"""app/config.py — 统一配置管理。

将 graph_config.json + 代码默认 + 环境变量统一为单一配置源。
所有模块从 config 读取，不再各自读环境变量或硬编码默认值。

使用方式：
    from app.config import get_config
    config = get_config()
    logger.info(config.graph.max_steps)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import logging

logger = logging.getLogger(__name__)


# ============================================================================
# 嵌套配置模型
# ============================================================================

class APIKeysConfig(BaseModel):
    """API 密钥配置。"""
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    deepseek_api_key: Optional[str] = None
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    glm_api_key: Optional[str] = None
    qwen_api_key: Optional[str] = None
    dashscope_api_key: Optional[str] = None
    openrouter_api_key: Optional[str] = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_chat_model: str = "openai/gpt-4o"
    openrouter_proxy: Optional[str] = None


class ServerConfig(BaseModel):
    """服务器配置。"""
    host: str = "0.0.0.0"
    port: int = 8765
    io_workers: int = 4
    api_timeout: int = 120
    bg_timeout: int = 90
    max_bg_tasks: int = 16


class GraphConfig(BaseModel):
    """图执行配置。"""
    max_steps: int = 50
    max_empty_yields: int = 3
    max_task_tokens: int = 0  # 0 表示无限制
    max_context_tokens: int = 128000
    node_timeout: int = 0  # 0 表示无超时
    planner_max_tokens: int = 800
    step_budget_factor: float = 3.0
    explore_nudge: int = 6
    quality_nudge_limit: int = 0


class ToolsConfig(BaseModel):
    """工具配置。"""
    disable_tools: List[str] = Field(default_factory=list)
    tool_cache_ttl: int = 30
    tool_timeout: int = 180
    cmd_circuit_fails: int = 6
    cmd_circuit_window: int = 10


class HITLConfig(BaseModel):
    """人工审批配置。"""
    hitl_mode: str = "default"  # default / strict / off


class AutomationConfig(BaseModel):
    """定时任务调度配置。"""
    scan_interval: float = 20.0  # 扫描间隔（秒）
    run_timeout: float = 900.0  # 单次执行超时（秒）
    default_budget: int = 24  # 默认步数预算


class StorageConfig(BaseModel):
    """存储配置。"""
    workdir: str = "./workspace"
    memory_path: str = "./data/memory"
    programs_dir: str = "./programs"
    skills_dirs: List[str] = Field(default_factory=list)
    history_file: str = "./data/history.json"
    # 数据库路径
    artifacts_db: str = "./data/artifacts.db"
    artifact_db: str = "./data/artifact.db"
    automation_db: str = "./data/automation.db"
    checkpoint_db: str = "./data/checkpoint.db"
    feedback_db: str = "./data/feedback.db"
    ledger_db: str = "./data/ledger.db"
    task_db: str = "./data/task.db"
    transcripts_db: str = "./data/transcripts.db"


class MemoryConfig(BaseModel):
    """记忆配置。"""
    memory_distill: bool = True
    memory_semantic: bool = True
    mem_conv_distill: bool = True
    # 嵌入配置
    embed_backend: str = "fastembed"
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_model_hf: str = "BAAI/bge-small-en-v1.5"
    embed_providers: List[str] = Field(default_factory=list)
    embed_url: Optional[str] = None
    embed_timeout: int = 30
    fastembed_cache_path: Optional[str] = None
    # 记忆容量与生命周期
    capacity: int = 500  # 活跃记忆容量上限（LRU 淘汰）
    ttl_days: int = 90  # 低分记忆休眠期上限
    retract_ttl_days: int = 7  # 已撤回条目物理清理周期
    decay_half_life_days: float = 30.0  # M1 衰减半衰期
    scene_sim_cutoff: float = 0.50  # 情景语义检索相关性下限


class ProgramConfig(BaseModel):
    """程序图配置。"""
    auto_compile: bool = True
    program_routing: bool = False


class ProxyConfig(BaseModel):
    """代理配置。"""
    http_proxy: Optional[str] = None
    https_proxy: Optional[str] = None


class MiscConfig(BaseModel):
    """其他配置。"""
    read_jail: bool = False
    rollback_keep: int = 64
    trace_echo: bool = False


# ============================================================================
# 主配置模型
# ============================================================================

class Settings(BaseSettings):
    """统一配置模型。

    所有配置项都可以通过环境变量覆盖，环境变量前缀为 SA_。
    例如：SA_MAX_STEPS=100 会覆盖 graph.max_steps。
    """
    model_config = SettingsConfigDict(
        env_prefix="SA_",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    # API 密钥
    api: APIKeysConfig = Field(default_factory=APIKeysConfig)

    # 服务器
    server: ServerConfig = Field(default_factory=ServerConfig)

    # 图执行
    graph: GraphConfig = Field(default_factory=GraphConfig)

    # 工具
    tools: ToolsConfig = Field(default_factory=ToolsConfig)

    # HITL
    hitl: HITLConfig = Field(default_factory=HITLConfig)

    # 定时任务
    automation: AutomationConfig = Field(default_factory=AutomationConfig)

    # 存储
    storage: StorageConfig = Field(default_factory=StorageConfig)

    # 记忆
    memory: MemoryConfig = Field(default_factory=MemoryConfig)

    # 程序
    program: ProgramConfig = Field(default_factory=ProgramConfig)

    # 代理
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)

    # 其他
    misc: MiscConfig = Field(default_factory=MiscConfig)

    # 图拓扑（从 graph_config.json 加载）
    graph_spec: Optional[Dict[str, Any]] = None


# ============================================================================
# 配置单例
# ============================================================================

_config_instance: Optional[Settings] = None


def get_config() -> Settings:
    """获取全局配置单例。

    首次调用时从环境变量和默认值初始化配置。
    后续调用返回同一个实例。
    """
    global _config_instance
    if _config_instance is None:
        _config_instance = Settings()
    return _config_instance


def reload_config() -> Settings:
    """重新加载配置（用于测试或配置变更后）。"""
    global _config_instance
    _config_instance = Settings()
    return _config_instance


def load_graph_spec(config_path: Optional[str] = None) -> Dict[str, Any]:
    """从 graph_config.json 加载图拓扑。

    Args:
        config_path: 配置文件路径，默认为项目根目录下的 graph_config.json

    Returns:
        图拓扑字典
    """
    import json

    if config_path is None:
        # 默认为项目根目录下的 graph_config.json
        config_path = Path(__file__).parent.parent / "graph_config.json"

    config_path = Path(config_path)
    if not config_path.exists():
        return {}

    with open(config_path, encoding="utf-8") as f:
        return json.load(f)


# ============================================================================
# 兼容性辅助函数
# ============================================================================

def env(key: str, default: Any = None) -> Any:
    """兼容旧代码：从环境变量读取配置。

    新代码应该使用 get_config() 而不是这个函数。
    这个函数仅用于过渡期间的兼容性。
    """
    return os.environ.get(key, default)
