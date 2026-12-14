"""app/config/base.py — 基础配置（pydantic-settings 驱动的 Settings 单例）。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import logging

logger = logging.getLogger(__name__)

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
    max_steps: int = 0  # 0 表示不限
    max_empty_yields: int = 0
    max_task_tokens: int = 0  # 0 表示无限制
    max_context_tokens: int = 128000
    node_timeout: int = 0  # 0 表示不限制节点总运行时间
    planner_max_tokens: int = 128000
    step_budget_factor: float = 3.0
    explore_nudge: int = 6
    quality_nudge_limit: int = 0

class ToolsConfig(BaseModel):
    """工具配置。"""
    disable_tools: List[str] = Field(default_factory=list)
    tool_cache_ttl: int = 30
    tool_timeout: int = 0  # 0 表示不限；可用 SA_TOOL_TIMEOUT 显式设置秒数。
    cmd_circuit_fails: int = 6
    cmd_circuit_window: int = 10

class HITLConfig(BaseModel):
    """人工审批配置。"""
    hitl_mode: str = "default"  # default / strict / off
    approval_timeout_s: float = 1800.0

class AutomationConfig(BaseModel):
    """定时任务调度配置。"""
    scan_interval: float = 20.0  # 扫描间隔（秒）
    run_timeout: float = 0.0  # 0 表示不限制定时任务总运行时间
    default_budget: int = 0  # 0 表示不限

class StorageConfig(BaseModel):
    """存储配置。"""
    workdir: str = "./workspace"
    memory_path: str = "./data/memory"
    programs_dir: str = "./programs"
    skills_dirs: List[str] = Field(default_factory=list)
    history_file: str = "./data/history.json"
    artifacts_db: str = "./data/artifacts.db"
    automation_db: str = "./data/automation.db"
    checkpoint_db: str = "./data/checkpoint.db"
    session_checkpoints_db: str = "./data/session_checkpoints.db"  # 会话崩溃恢复检查点
    feedback_db: str = "./data/feedback.jsonl"
    ledger_db: str = "./data/ledger.db"
    auth_db: str = "./data/auth.db"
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
    embed_backend: str = "fastembed"
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_model_hf: str = "BAAI/bge-small-en-v1.5"
    embed_providers: List[str] = Field(default_factory=list)
    embed_url: Optional[str] = None
    embed_timeout: int = 30
    fastembed_cache_path: Optional[str] = None
    capacity: int = 500  # 活跃记忆容量上限（LRU 淘汰）
    ttl_days: int = 90  # 低分记忆休眠期上限
    retract_ttl_days: int = 7  # 已撤回条目物理清理周期
    decay_half_life_days: float = 30.0  # M1 衰减半衰期
    scene_sim_cutoff: float = 0.50  # 情景语义检索相关性下限

class ProgramConfig(BaseModel):
    """程序图配置。"""
    auto_compile: bool = True
    program_routing: bool = True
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

class SecurityConfig(BaseModel):
    """安全配置。"""
    cors_origins: str = "http://127.0.0.1:8765,http://localhost:8765"
    allowed_hosts: str = "*"
    enable_docs: bool = True
    debug: bool = False
    jwt_secret_key: Optional[str] = None
    rate_limit_per_minute: int = Field(default=100, ge=0)
    daily_token_limit: int = Field(default=0, ge=0)
    max_concurrent_llm_requests: int = Field(default=4, ge=0)
    allow_model_config_edit: bool = True
    enable_auth: bool = False

    @property
    def cors_origins_list(self) -> List[str]:
        """解析 CORS 来源为列表。"""
        if self.cors_origins == "*":
            return ["*"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_hosts_list(self) -> List[str]:
        """解析允许的 Host 为列表。"""
        if self.allowed_hosts == "*":
            return ["*"]
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

class SnapshotConfig(BaseModel):
    """文件级快照配置。"""
    enabled: bool = True
    keep: int = 100

class Settings(BaseSettings):
    """统一配置模型。"""
    model_config = SettingsConfigDict(
        env_prefix="SA_",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    api: APIKeysConfig = Field(default_factory=APIKeysConfig)

    server: ServerConfig = Field(default_factory=ServerConfig)

    graph: GraphConfig = Field(default_factory=GraphConfig)

    tools: ToolsConfig = Field(default_factory=ToolsConfig)

    hitl: HITLConfig = Field(default_factory=HITLConfig)

    automation: AutomationConfig = Field(default_factory=AutomationConfig)

    storage: StorageConfig = Field(default_factory=StorageConfig)

    memory: MemoryConfig = Field(default_factory=MemoryConfig)

    program: ProgramConfig = Field(default_factory=ProgramConfig)

    proxy: ProxyConfig = Field(default_factory=ProxyConfig)

    misc: MiscConfig = Field(default_factory=MiscConfig)

    security: SecurityConfig = Field(default_factory=SecurityConfig)

    snapshot: SnapshotConfig = Field(default_factory=SnapshotConfig)

    graph_spec: Optional[Dict[str, Any]] = None

_config_instance: Optional[Settings] = None

def get_config() -> Settings:
    """获取全局配置单例。"""
    global _config_instance
    if _config_instance is None:
        env_vars = load_dotenv_env()
        for k, v in env_vars.items():
            if k not in os.environ:  # 系统环境变量优先级更高
                os.environ[k] = v
        _config_instance = Settings()
    return _config_instance

def project_root() -> Path:
    return Path(__file__).resolve().parents[2]

def _get_env_file() -> Path:
    """根据 ENV 环境变量选择加载哪个配置文件。"""
    env_name = os.getenv("ENV", "").lower().strip()
    root = project_root()

    if env_name in ("dev", "development", "local"):
        candidate = root / ".env.dev"
        if candidate.is_file():
            return candidate
    elif env_name in ("prod", "production"):
        candidate = root / ".env.prod"
        if candidate.is_file():
            return candidate
    elif env_name in ("staging", "stage"):
        candidate = root / ".env.staging"
        if candidate.is_file():
            return candidate

    return root / ".env"

def load_dotenv_env(path: Optional[Path] = None) -> Dict[str, str]:
    """极简 .env 解析（与 mcp_servers.load_env 同语义，config 层不反向依赖上层）。"""
    env_path = path or _get_env_file()
    out: Dict[str, str] = {}
    try:
        if not env_path.is_file():
            logger.debug("配置文件不存在: %s", env_path)
            return out
        logger.info("加载配置文件: %s (ENV=%s)", env_path.name, os.getenv("ENV", "default"))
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
    """重新加载配置（测试或配置变更后）。"""
    global _config_instance
    if reload_dotenv:
        for _k, _v in load_dotenv_env().items():
            os.environ[_k] = _v
    _config_instance = Settings()
    return _config_instance

def load_graph_spec(config_path: Optional[str] = None) -> Dict[str, Any]:
    """从 graph_config.json 加载图拓扑。"""
    import json

    if config_path is None:
        config_path = Path(__file__).resolve().parents[2] / "graph_config.json"

    config_path = Path(config_path)
    if not config_path.exists():
        return {}

    with open(config_path, encoding="utf-8") as f:
        return json.load(f)
