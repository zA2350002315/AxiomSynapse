"""工具组持久化测试（runtime_settings.json 通道）。

背景：POST /api/groups 只改内存，重启后工具组悄悄回退默认——设置面板的
改动无法保持。复用 settings_store 的 runtime_settings.json 通道（与
max_steps/max_context_tokens 同源），落盘 + 启动读取。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import settings_store as ss  # noqa: E402


@pytest.fixture
def isolated_store(monkeypatch, tmp_path):
    """把 _CONFIG_PATH 指到临时目录，避免读写真实 runtime_settings.json。"""
    cfg = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(ss, "_CONFIG_PATH", cfg)
    return cfg


def test_default_tool_groups_when_absent(isolated_store):
    """无配置文件 → 返回默认核心组。"""
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ss.DEFAULT_TOOL_GROUPS
    assert isolated_store.is_file(), "首次读取应生成合法配置文件"


def test_save_and_reload_roundtrip(isolated_store):
    """保存 → 重读一致（重启保持的核心语义）。"""
    ss.save_runtime_settings(active_tool_groups=["filesystem", "browser"],
                             tool_groups_given=True)
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ["filesystem", "browser"]


def test_save_null_means_all(isolated_store):
    """null = 用户显式选择全量注入；重读仍为 None（不回退默认组）。"""
    ss.save_runtime_settings(active_tool_groups=None, tool_groups_given=True)
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] is None


def test_save_without_flag_keeps_existing(isolated_store):
    """max_steps 等旧调用方不传组参数 → 不改动已存的组配置（向后兼容）。"""
    ss.save_runtime_settings(active_tool_groups=["filesystem"], tool_groups_given=True)
    ss.save_runtime_settings(max_steps=60)  # 旧签名调用
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ["filesystem"]
    assert s["max_steps"] == 60


def test_corrupt_config_falls_back_to_default(isolated_store):
    """配置文件损坏 → 回退默认核心组（不崩、可自愈）。"""
    isolated_store.write_text("{not-json", encoding="utf-8")
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ss.DEFAULT_TOOL_GROUPS


def test_invalid_shape_falls_back_to_default(isolated_store):
    """手改配置把组写成字符串 → 归一化回默认组（防手改配置搞挂引擎）。"""
    import json
    isolated_store.write_text(json.dumps({"active_tool_groups": "filesystem"}),
                              encoding="utf-8")
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ss.DEFAULT_TOOL_GROUPS


def test_save_sanitizes_invalid_groups(isolated_store):
    """save 收到非法形态（字符串）→ 归一化回默认组而不是写坏配置。"""
    ss.save_runtime_settings(active_tool_groups="browser", tool_groups_given=True)
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ss.DEFAULT_TOOL_GROUPS


def test_default_groups_constant_matches_server_baseline():
    """默认组 = 核心四组（comfyui/browser/a2a 按需激活——README 与 mcp_servers 同源语义；
    生图默认走 OpenAI Images 兼容通道，不强制依赖本地 ComfyUI）。"""
    assert ss.DEFAULT_TOOL_GROUPS == ["filesystem", "tavily", "context7", "local"]


def test_missing_field_means_default_but_explicit_null_means_all(isolated_store):
    """旧配置文件（无组字段）→ 默认组；显式 null → 全量。二者语义必须区分。"""
    import json
    # 旧版配置（只有两个数值字段）
    isolated_store.write_text(json.dumps({"max_steps": 60, "max_context_tokens": 20000}),
                              encoding="utf-8")
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] == ss.DEFAULT_TOOL_GROUPS, "缺失字段应回默认组"
    # 显式 null
    isolated_store.write_text(json.dumps({"active_tool_groups": None}), encoding="utf-8")
    s = ss.load_runtime_settings()
    assert s["active_tool_groups"] is None, "显式 null 是『全量』语义"
