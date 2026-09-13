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
    node_timeout: int = 180  # 节点级超时（秒），0 表示无超时；默认 180s 防 LLM 无限挂起
    planner_max_tokens: int = 800
    step_budget_factor: float = 3.0
    explore_nudge: int = 6
    quality_nudge_limit: int = 0


class ToolsConfig(BaseModel):
    """工具配置。"""
    disable_tools: List[str] = Field(default_factory=list)
    tool_cache_ttl: int = 30
    tool_timeout: int = 600  # 全局工具超时（秒），可用 SA_TOOL_TIMEOUT 覆盖；powershell 内部上限同此量级
    cmd_circuit_fails: int = 6
    cmd_circuit_window: int = 10


class HITLConfig(BaseModel):
    """人工审批配置。"""
    hitl_mode: str = "default"  # default / strict / off
    # 审批挂起超时（秒）：超时未审批自动拒绝作废（清理挂起态与待执行批次），
    # 避免会话被陈旧审批永久卡住。0 = 关闭超时（永久等待，旧行为）。
    # 环境变量：SA_HITL__APPROVAL_TIMEOUT_S
    approval_timeout_s: float = 1800.0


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
    # 数据库路径（相对路径锚定项目根，统一经 app.storage.db_path 解析）
    artifacts_db: str = "./data/artifacts.db"
    automation_db: str = "./data/automation.db"
    checkpoint_db: str = "./data/checkpoint.db"
    feedback_db: str = "./data/feedback.jsonl"
    ledger_db: str = "./data/ledger.db"
    task_db: str = "./data/task.db"
    transcripts_db: str = "./data/transcripts.db"
    memory_db: str = "./data/memory.db"
    durable_tasks_db: str = "./data/durable_tasks.db"
    orchestration_history_db: str = "./data/orchestration_history.db"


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
    allow_kernel_write_tools: bool = False  # 内核写类工具总开关：False=仅程序场景放开，True=普通loop也允许
    allow_code_node: bool = False  # 工作流 code 节点开关：默认关闭，True=允许受限执行用户代码


class ProxyConfig(BaseModel):
    """代理配置。"""
    http_proxy: Optional[str] = None
    https_proxy: Optional[str] = None


class MiscConfig(BaseModel):
    """其他配置。"""
    read_jail: bool = False
    rollback_keep: int = 64
    trace_echo: bool = False


class SnapshotConfig(BaseModel):
    """文件级快照配置。"""
    enabled: bool = True
    keep: int = 100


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

    # 文件快照
    snapshot: SnapshotConfig = Field(default_factory=SnapshotConfig)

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


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def load_dotenv_env(path: Optional[Path] = None) -> Dict[str, str]:
    """极简 .env 解析（与 mcp_servers.load_env 同语义，config 层不反向依赖上层）。

    - 跳过空行/注释行，行内 ``# comment`` 注释按 ``" #"`` 切分；
    - 值去首尾空白与成对引号；只读不写 os.environ。
    """
    env_path = path or (project_root() / ".env")
    out: Dict[str, str] = {}
    try:
        if not env_path.is_file():
            return out
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if " #" in value:
                value = value.split(" #")[0].strip()
            key = key.strip()
            if key:
                out[key] = value
    except Exception:  # noqa: BLE001 - .env 不可读时静默回退纯环境变量
        logger.warning(".env 读取失败: %s", env_path, exc_info=True)
    return out


def reload_config(*, reload_dotenv: bool = True) -> Settings:
    """重新加载配置（测试或配置变更后）。

    ``reload_dotenv=True``（默认）：先重读项目根 ``.env`` 并**覆盖**同名
    os.environ——bootstrap.init 用 setdefault 注入（不覆盖已存在键），否则
    .env 文件改了之后单纯重建 Settings 仍读到旧环境变量，热更新对 .env 无效。
    真实环境变量（部署时显式 export、不在 .env 文件里的）不受影响。
    """
    global _config_instance
    if reload_dotenv:
        for _k, _v in load_dotenv_env().items():
            os.environ[_k] = _v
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
