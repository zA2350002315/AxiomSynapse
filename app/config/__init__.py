"""app.config —— 统一配置层（配置包）。

本包把原先分散的三个配置源纳入同一命名空间管理，**严格保持向后兼容**：

子模块职责
----------
- ``app.config.base``     —— pydantic-settings 驱动的 ``Settings`` 单例
                            （原 ``app/config.py``）。覆盖 api/server/graph/tools/
                            hitl/automation/storage/memory/program/proxy/misc/
                            security/snapshot 等嵌套配置。
- ``app.config.models``   —— models.json 模型/提供商配置（原 ``app/models_config.py``）。
                            含 load_models/save_models/upsert_provider/upsert_model/
                            set_default_model/seed_defaults 等，带 mtime 缓存。
- ``app.config.runtime``  —— runtime_settings.json 运行时设置（原 ``app/settings_store.py``）。
                            含 load_runtime_settings/save_runtime_settings、
                            DEFAULT_MAX_STEPS/DEFAULT_MAX_CONTEXT_TOKENS/
                            DEFAULT_TOOL_GROUPS。
- ``app.config._signal`` —— 内部配置变更信号总线（on_config_change 注册机制）。

配置优先级（高 → 低）
---------------------
1. **环境变量**：``base`` 用前缀 ``SA_``，嵌套字段用 ``SA_<SECTION>__<FIELD>``
   （如 ``SA_GRAPH__MAX_STEPS``、``SA_HITL__APPROVAL_TIMEOUT_S``）；``models``/``runtime``
   的部分字段也可读环境变量（如 ``SA_TIER_<TIER>``、``SA_MAX_STEPS``）。
2. **配置文件**：``.env`` / ``.env.<ENV>``（按 ``ENV`` 环境变量选择，见 base.
   ``_get_env_file``）；models.json（项目根）；runtime_settings.json（项目根）。
3. **代码默认值**：各嵌套 BaseModel 的 Field 默认 / runtime 的 DEFAULT_* 常量。

统一访问
--------
    from app.config import get_config, Settings, reload_config, load_dotenv_env
    from app.config import load_models, save_models, set_default_model
    from app.config import load_runtime_settings, save_runtime_settings
    from app.config import on_config_change   # 配置变更回调注册

向后兼容
--------
旧模块名仍然可用，均为指向本包子模块的薄 re-export 层（经 sys.modules 别名，
monkeypatch 模块属性的测试仍穿透到真实实现）：
    - ``app.config``          ≡ 本包（原 ``app/config.py`` 文件已迁入 ``base.py``）
    - ``app.models_config``   ≡ ``app.config.models``
    - ``app.settings_store``  ≡ ``app.config.runtime``
"""
from __future__ import annotations

# ---- 基础配置（Settings 单例） ----
from .base import (  # noqa: F401
    APIKeysConfig,
    AutomationConfig,
    GraphConfig,
    HITLConfig,
    MiscConfig,
    MemoryConfig,
    ProgramConfig,
    ProxyConfig,
    SecurityConfig,
    ServerConfig,
    Settings,
    SnapshotConfig,
    StorageConfig,
    ToolsConfig,
    get_config,
    project_root,
    load_dotenv_env,
    reload_config,
    load_graph_spec,
)

# ---- 模型/提供商配置（models.json） ----
from .models import (  # noqa: F401
    MODELS_FILE,
    WIRE_APIS,
    configured_default_base_url,
    configured_default_model,
    delete_connection,
    delete_model,
    delete_provider,
    discover_models,
    get_model,
    get_provider,
    load_models,
    model_for_tier,
    resolve_key,
    save_models,
    seed_defaults,
    set_default_model,
    test_connection,
    upsert_connection,
    upsert_model,
    upsert_provider,
)

# ---- 运行时设置（runtime_settings.json） ----
from .runtime import (  # noqa: F401
    DEFAULT_MAX_CONTEXT_TOKENS,
    DEFAULT_MAX_STEPS,
    DEFAULT_TOOL_GROUPS,
    load_runtime_settings,
    save_runtime_settings,
)
# 统一三轨配置入口（环境变量 > runtime_settings.json > config.yaml > 默认值）
from ..services.config_loader import get_setting  # noqa: F401

# ---- 配置变更信号 ----
from ._signal import on_config_change  # noqa: F401

__all__ = [
    # base
    "APIKeysConfig", "AutomationConfig", "GraphConfig", "HITLConfig",
    "MiscConfig", "MemoryConfig", "ProgramConfig", "ProxyConfig",
    "SecurityConfig", "ServerConfig", "Settings", "SnapshotConfig",
    "StorageConfig", "ToolsConfig",
    "get_config", "project_root", "load_dotenv_env", "reload_config",
    "load_graph_spec",
    # models
    "MODELS_FILE", "WIRE_APIS",
    "configured_default_base_url", "configured_default_model",
    "delete_connection", "delete_model", "delete_provider",
    "discover_models", "get_model", "get_provider", "load_models",
    "model_for_tier", "resolve_key", "save_models", "seed_defaults",
    "set_default_model", "test_connection", "upsert_connection",
    "upsert_model", "upsert_provider",
    # runtime
    "DEFAULT_MAX_CONTEXT_TOKENS", "DEFAULT_MAX_STEPS", "DEFAULT_TOOL_GROUPS",
    "load_runtime_settings", "save_runtime_settings",
    # unified entry
    "get_setting",
    # signal
    "on_config_change",
]
