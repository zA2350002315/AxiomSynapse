"""app/config/runtime.py —— 运行时设置持久化（runtime_settings.json）。

本模块由原 ``app/settings_store.py`` 迁移而来，行为与默认值完全不变。

存储「最大执行步数」「上下文预算」两个运行时可调参数，落盘 runtime_settings.json（项目根）。
环境变量（SA_MAX_STEPS / SA_MAX_CONTEXT_TOKENS）仍具最高优先级，server.py 启动时按
"环境变量 → 持久化文件 → 内置默认值"的顺序解析。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from ._signal import notify_config_change

# 本文件位于 <root>/app/config/runtime.py，上溯两级即项目根
_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _ROOT / "runtime_settings.json"

DEFAULT_MAX_STEPS = 0  # 0 表示不限
# 上下文预算 = 渐进压缩触发线（P1-1，2026-09-06：24000 → 60000）。
# 依据：24000 远低于锚头 24 条 + 保留窗口的固有体积（长对话实测输入 31k→91k
# token 全正常），导致压缩每轮必触发、压完仍超预算的空转——每轮烧 ~9.3s 摘要
# LLM + 锚后断点每轮变化 → 跨轮首调缓存全损。60000 低于现代模型上下文
# （全部 ≥64k，实测 91k 无恙）且远高于日常对话增速，压缩降为每 ~5 轮一次。
DEFAULT_MAX_CONTEXT_TOKENS = 60000

# 工具组默认白名单（单一真源；server.py ToolAgent 构造与 e2e_run.js 与此对齐）。
# schema 是 input 大头，browser(~20 长schema 工具)/a2a(暂停)/fetch(http_get 可代) 默认不注入。
# comfyui：默认激活——装了 comfy-mcp 即开箱即用，否则生图任务会退化成 http_get 裸打 REST API。
DEFAULT_TOOL_GROUPS = ["tavily", "context7", "local"]  # filesystem MCP 已由内建工具替代

_DEFAULT: Dict[str, Any] = {
    "max_steps": DEFAULT_MAX_STEPS,
    "max_context_tokens": DEFAULT_MAX_CONTEXT_TOKENS,
    "tool_lock_tier": "medium",
}


def _sanitize_tool_groups(value: Any, *, missing: bool = False) -> list | None:
    """归一化持久化的工具组配置。

    - 显式 null → None（用户选择全量注入，对齐 set_active_groups(None) 语义）；
    - list[str] → 原样；非法形态（字符串/数字/元素非 str）→ 回退默认组（防手改配置搞挂引擎）。

    2026-09-04：改为「默认按需挂载」——字段缺失回退默认核心组（而非全量）。
    起因：全量注入 131 工具 = 107,910 字符/步，C 盘扫描任务实测每步 in≈43k token。
    未激活组经 enable_tool_group 按需激活（工具目录里可见组名），调用未注入工具时
    引擎还有无损兜底自动激活——能力不丢。想回到全量：POST /api/tool-groups {"groups": null}。
    """
    if missing:
        return list(DEFAULT_TOOL_GROUPS)  # 默认按需：只挂核心组
    if value is None:
        return None
    if isinstance(value, list) and all(isinstance(g, str) and g.strip() for g in value):
        return [g.strip() for g in value]
    return list(DEFAULT_TOOL_GROUPS)


def load_runtime_settings() -> Dict[str, int]:
    """读取持久化的运行时设置；文件缺失/损坏时回退默认值并尝试修复落盘。"""
    data: Dict[str, Any] = dict(_DEFAULT)
    try:
        if _CONFIG_PATH.is_file():
            data.update(json.loads(_CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - 读取异常直接回退默认值
        pass

    try:
        max_steps = int(data.get("max_steps", DEFAULT_MAX_STEPS))
    except (TypeError, ValueError):
        max_steps = DEFAULT_MAX_STEPS

    try:
        max_context_tokens = int(data.get("max_context_tokens", DEFAULT_MAX_CONTEXT_TOKENS))
    except (TypeError, ValueError):
        max_context_tokens = DEFAULT_MAX_CONTEXT_TOKENS

    # 确保文件至少存在一份合法配置（文件缺失时直接写入，避免调用 save 造成递归）
    if not _CONFIG_PATH.is_file():
        try:
            _CONFIG_PATH.write_text(
                json.dumps(
                    {"max_steps": max(0, max_steps), "max_context_tokens": max(2000, max_context_tokens)},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001 - 写失败不影响内存态
            pass

    # tool_lock_tier：weak/medium/strict，非法值回退 medium
    _tier = str(data.get("tool_lock_tier", "medium")).lower()
    if _tier not in ("weak", "medium", "strict"):
        _tier = "medium"

    return {
        "max_steps": max(0, max_steps),
        "max_context_tokens": max(2000, max_context_tokens),
        "tool_lock_tier": _tier,
        # 缺失（旧配置文件）→ 默认核心组；显式 null → 全量语义，二者必须区分
        "active_tool_groups": _sanitize_tool_groups(
            data.get("active_tool_groups"),
            missing="active_tool_groups" not in data,
        ),
    }


def get_max_steps() -> int:
    """统一读取 max_steps 运行时默认值（单一真源）。

    优先级：runtime_settings.json（前端 UI 可配）> 内置回退 DEFAULT_MAX_STEPS(0，不限)。
    环境变量 SA_MAX_STEPS 由 bootstrap 在构造 ToolAgent 时另行叠加（启动期一次性），
    不在此处重复解析。

    历史上 max_steps 四处硬编码不一致（主代理 40 / 子代理 12~30 / api_chat 30/60），
    导致子代理过早熔断、主代理行为不可预测。所有入口（ToolAgent / AgentWorker /
    api_chat 回退值）统一走此函数，消除分叉。
    """
    try:
        return max(0, int(load_runtime_settings().get("max_steps", DEFAULT_MAX_STEPS)))
    except Exception:  # noqa: BLE001 - 读盘异常回退内置默认，不阻断 import
        return DEFAULT_MAX_STEPS


def save_runtime_settings(
    max_steps: int | None = None,
    max_context_tokens: int | None = None,
    active_tool_groups: list | None = None,
    tool_lock_tier: str | None = None,
    *,
    tool_groups_given: bool = False,
) -> Dict[str, Any]:
    """写入运行时设置并落盘；任一参数为 None 时保留原值。

    ``active_tool_groups`` 语义：None + tool_groups_given=False → 不改动；
    None + tool_groups_given=True → 显式存 null（用户选择全量注入）；
    list[str] → 存该白名单。
    """
    current = load_runtime_settings()
    if max_steps is not None:
        current["max_steps"] = max(0, int(max_steps))
    if max_context_tokens is not None:
        current["max_context_tokens"] = max(2000, int(max_context_tokens))
    if tool_lock_tier is not None:
        _t = str(tool_lock_tier).lower()
        current["tool_lock_tier"] = _t if _t in ("weak", "medium", "strict") else "medium"
    if tool_groups_given:
        current["active_tool_groups"] = _sanitize_tool_groups(active_tool_groups)
    try:
        _CONFIG_PATH.write_text(
            json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001 - 落盘失败不影响内存态，调用方已 set
        pass
    # 2026-09-22 性能优化：失效 get_lock_thresholds() 缓存，确保下次工具调用读取新值
    try:
        from app.agent_engine.guard_mixin import invalidate_lock_thresholds_cache
        invalidate_lock_thresholds_cache()
    except Exception:  # noqa: BLE001 - 缓存失效失败不影响主流程
        pass
    # 广播配置变更事件（供上层失效各自的派生缓存）
    notify_config_change("runtime")
    return current
