"""app/config/base.py — 基础配置（pydantic-settings 驱动的 Settings 单例）。

本模块由原 ``app/config.py`` 迁移而来，行为与默认值完全不变。
统一配置包 ``app.config`` 的其余子模块：
  - ``app.config.models``  —— models.json 模型/提供商配置
  - ``app.config.runtime`` —— runtime_settings.json 运行时设置

配置优先级（高 → 低）：
  1. 环境变量（前缀 ``SA_``，嵌套用 ``SA_<SECTION>__<FIELD>``）
  2. ``.env`` / ``.env.<ENV>`` 文件（按 ``ENV`` 环境变量选择）
  3. 代码内默认值（各嵌套 BaseModel 的 Field 默认）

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
    # 审批挂起超时（秒）：超时未审批自动拒绝作废（清理挂起态与待执行批次），
    # 避免会话被陈旧审批永久卡住。0 = 关闭超时（永久等待，旧行为）。
    # 环境变量：SA_HITL__APPROVAL_TIMEOUT_S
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
    # 数据库路径（相对路径锚定项目根，统一经 app.storage.db_path 解析）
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
    # CORS 允许的来源，逗号分隔。默认仅放行本机前端，生产环境必须改成具体域名
    # 例: https://your-domain.com,https://admin.your-domain.com
    cors_origins: str = "http://127.0.0.1:8765,http://localhost:8765"
    # 允许的 Host 头，逗号分隔，生产环境不能用 *
    allowed_hosts: str = "*"
    # 是否开启 API 文档（生产环境建议关闭）
    enable_docs: bool = True
    # 是否开启 debug 模式
    debug: bool = False
    # JWT 密钥（生产环境必须通过环境变量设置）
    jwt_secret_key: Optional[str] = None
    # 每个认证主体每分钟最大 API 请求数；0 表示关闭通用限流
    rate_limit_per_minute: int = Field(default=100, ge=0)
    # 每个认证主体每天可用 Token 数；调用前预留、返回后按实际用量结算；0 表示不限制
    daily_token_limit: int = Field(default=500000, ge=0)
    # 进程级并发模型调用数；0 表示不限制
    max_concurrent_llm_requests: int = Field(default=4, ge=0)
    # 是否允许前端编辑模型配置（生产环境建议关闭）
    # 关闭后：前端只能查看模型列表，不能修改 provider/api_key
    # 生产环境用环境变量注入 API Key，通过 .env 配置
    allow_model_config_edit: bool = True
    # 是否启用全局 JWT 认证（生产环境开启，开发环境关闭方便调试）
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

    # 安全配置
    security: SecurityConfig = Field(default_factory=SecurityConfig)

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

    首次调用时从 .env 文件 + 环境变量初始化配置。
    后续调用返回同一个实例。
    """
    global _config_instance
    if _config_instance is None:
        # 先加载 .env 文件到环境变量（pydantic-settings 会自动读取）
        env_vars = load_dotenv_env()
        for k, v in env_vars.items():
            if k not in os.environ:  # 系统环境变量优先级更高
                os.environ[k] = v
        _config_instance = Settings()
    return _config_instance


def project_root() -> Path:
    # 本文件位于 <root>/app/config/base.py，上溯两级即项目根
    return Path(__file__).resolve().parents[2]


def _get_env_file() -> Path:
    """根据 ENV 环境变量选择加载哪个配置文件。

    优先级：
      ENV=dev / development / local  → .env.dev
      ENV=prod / production         → .env.prod
      ENV=staging / stage           → .env.staging
      其他 / 不设置                  → .env（默认，兼容旧逻辑）

    如果指定环境的文件不存在，回退到默认 .env。
    """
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
    """极简 .env 解析（与 mcp_servers.load_env 同语义，config 层不反向依赖上层）。

    - 自动根据 ENV 环境变量选择配置文件（.env.dev / .env.prod / .env）
    - 跳过空行/注释行，行内 ``# comment`` 注释按 ``" #"`` 切分；
    - 值去首尾空白与成对引号；只读不写 os.environ。
    """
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
        # 本文件位于 <root>/app/config/base.py，上溯两级即项目根
        config_path = Path(__file__).resolve().parents[2] / "graph_config.json"

    config_path = Path(config_path)
    if not config_path.exists():
        return {}

    with open(config_path, encoding="utf-8") as f:
        return json.load(f)
