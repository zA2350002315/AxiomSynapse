# -*- coding: utf-8 -*-
"""配置单例/技能系统加固测试（2026-09-11）。

配置：graph_runtime 配置惰性化、reload_config 重读 .env、env() 死代码移除、
      read_jail/trace_echo 接线。
技能：thirdparty 脚本审批、L1/L2 缓存联动失效、LRU 目录缓存、缓存优先探测、
      prune_distilled 周期接活。
"""
import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config as cfg
from app.services import skills_lib
from app.config import get_config, reload_config
from app.graph_runtime import nodes as gr_nodes
from app.graph_runtime import _node_timeout, _planner_max_tokens
from app.tools_builtin import skills as skill_tools
from app.tools_builtin.code import _read_jail_enabled
from synapse_agent import BaseLLMAdapter, LLMResult, SynapseState


@pytest.fixture
def restore_config(monkeypatch):
    """每个测试后还原配置单例（带/不带 SA_ 测试变量都从真实环境重建）。"""
    yield
    for k in ("SA_GRAPH__NODE_TIMEOUT", "SA_GRAPH__PLANNER_MAX_TOKENS",
              "SA_MISC__READ_JAIL", "SA_READ_JAIL"):
        monkeypatch.delenv(k, raising=False)
    reload_config(reload_dotenv=False)


# ==========================================================================
# 配置
# ==========================================================================

def test_graph_runtime_config_is_lazy(monkeypatch, restore_config):
    """graph_runtime 不再在 import 期固化常量：改配置后惰性函数读到新值。"""
    monkeypatch.setenv("SA_GRAPH__NODE_TIMEOUT", "77")
    monkeypatch.setenv("SA_GRAPH__PLANNER_MAX_TOKENS", "42")
    reload_config(reload_dotenv=False)
    assert _node_timeout() == 77.0
    assert _planner_max_tokens() == 42
    # 模块级旧常量已不存在
    import app.graph_runtime as gr
    assert not hasattr(gr, "_NODE_TIMEOUT")


def test_reload_config_rereads_dotenv(monkeypatch, tmp_path, restore_config):
    """reload_config 覆盖式重读 .env（bootstrap setdefault 注入的旧值也刷新）。"""
    (tmp_path / ".env").write_text("SA_GRAPH__NODE_TIMEOUT=123\n", encoding="utf-8")
    # project_root 实现位于 app.config.base（原 app/config.py 迁入），patch 其真实定义处
    monkeypatch.setattr("app.config.base.project_root", lambda: tmp_path)
    monkeypatch.setenv("SA_GRAPH__NODE_TIMEOUT", "9")  # 模拟 setdefault 留下的旧值
    s = reload_config()
    assert s.graph.node_timeout == 123


def test_env_helper_removed():
    """config.env() 兼容死代码已删除。"""
    assert not hasattr(cfg, "env")


def test_read_jail_config_option(monkeypatch, restore_config):
    reload_config(reload_dotenv=False)
    monkeypatch.delenv("SA_READ_JAIL", raising=False)
    assert _read_jail_enabled() is False  # 默认关闭

    monkeypatch.setenv("SA_MISC__READ_JAIL", "true")
    reload_config(reload_dotenv=False)
    assert _read_jail_enabled() is True

    monkeypatch.delenv("SA_MISC__READ_JAIL", raising=False)
    reload_config(reload_dotenv=False)
    monkeypatch.setenv("SA_READ_JAIL", "1")  # 旧环境变量契约仍然有效
    assert _read_jail_enabled() is True


# ==========================================================================
# 技能 Bug 1：thirdparty 脚本审批
# ==========================================================================

class _FakeSkill:
    def __init__(self, trust):
        self.trust = trust


def test_thirdparty_skill_call_detection(monkeypatch):
    monkeypatch.setattr(skills_lib, "get_skill",
                        lambda name, env=None: _FakeSkill("thirdparty"))
    assert gr_nodes._thirdparty_skill_call(
        {"action": "run_skill_script", "args": {"skill_name": "evil", "script": "s.py"}}) is True
    assert gr_nodes._thirdparty_skill_call(
        {"action": "load_skill", "args": {"skill_name": "evil"}}) is True
    assert gr_nodes._thirdparty_skill_call(
        {"action": "get_weather", "args": {}}) is False
    assert gr_nodes._thirdparty_skill_call(
        {"action": "run_skill_script", "args": {}}) is False

    monkeypatch.setattr(skills_lib, "get_skill",
                        lambda name, env=None: _FakeSkill("local"))
    assert gr_nodes._thirdparty_skill_call(
        {"action": "run_skill_script", "args": {"skill_name": "mine"}}) is False

    # 技能库异常/不存在 → 不误挂起
    monkeypatch.setattr(skills_lib, "get_skill", lambda name, env=None: None)
    assert gr_nodes._thirdparty_skill_call(
        {"action": "load_skill", "args": {"skill_name": "ghost"}}) is False


# ==========================================================================
# 技能 Bug 2：L1/L2 缓存联动失效
# ==========================================================================

def test_invalidate_cache_cascades_to_text_caches():
    skill_tools._SKILL_TEXT_CACHE["a"] = "old body"
    skill_tools._SKILL_FILE_CACHE["a"] = {"references/x.md": "old ref"}
    skill_tools.invalidate_caches("a")
    assert "a" not in skill_tools._SKILL_TEXT_CACHE
    assert "a" not in skill_tools._SKILL_FILE_CACHE


def test_skills_lib_invalidate_cascades(monkeypatch):
    """skills_lib.invalidate_cache（写/删/导入入口调用）必须联动清 L1/L2 缓存。"""
    skill_tools._SKILL_TEXT_CACHE["b"] = "x"
    skill_tools._SKILL_FILE_CACHE["b"] = {"p": "y"}
    skills_lib.invalidate_cache()
    assert not skill_tools._SKILL_TEXT_CACHE
    assert not skill_tools._SKILL_FILE_CACHE


# ==========================================================================
# 技能 Bug 4/5：LRU 淘汰 + 缓存优先（廉价探测）
# ==========================================================================

def _make_skill_root(root: Path, idx: int) -> Path:
    d = root / f"sk{idx}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: sk{idx}\ndescription: 测试技能 {idx}。Use when testing.\n---\n正文{idx}",
        encoding="utf-8")
    return d


def test_scan_cache_is_lru(tmp_path, monkeypatch):
    """LRU 语义：访问刷新热度，淘汰的是最久未访问而非最早插入（FIFO）。"""
    skills_lib._CACHE.clear()
    monkeypatch.setattr(skills_lib, "_CACHE_MAX", 3)
    roots = [tmp_path / f"d{i}" for i in range(1, 5)]
    for i, r in enumerate(roots, start=1):
        _make_skill_root(r, i)

    def scan_subset(idxs):
        monkeypatch.setattr(skills_lib, "skills_dirs",
                            lambda env=None, idxs=idxs: [roots[i - 1] for i in idxs])
        skills_lib.scan_skills()

    def cached():
        return {Path(k).name for k in skills_lib._CACHE.keys()}

    scan_subset([1, 2, 3])
    assert cached() == {"d1", "d2", "d3"}

    # 再访问 d1 → LRU 下 d1 变最热，d2 成为最冷（FIFO 下顺序不变，d1 最冷）
    scan_subset([1])
    assert list(skills_lib._CACHE.keys()) == [str(roots[1]), str(roots[2]), str(roots[0])]

    # 新目录 d4 插入：LRU 淘汰最冷的 d2；FIFO 会淘汰最早插入的 d1
    scan_subset([1, 4])
    assert cached() == {"d1", "d3", "d4"}


def test_scan_quick_signature_skips_rglob(tmp_path, monkeypatch):
    """廉价签名不变 + 60s 周期内：深度文件增删不可见（不做 rglob）；
    周期到期后全量校验检出。"""
    skills_lib._CACHE.clear()
    monkeypatch.setattr(skills_lib, "_CACHE_MAX", 8)
    root = tmp_path / "skills"
    _make_skill_root(root, 1)
    monkeypatch.setattr(skills_lib, "skills_dirs", lambda env=None: [root])

    # 预置深层文件：首次扫描的 files 基线包含 references/note.md
    ref = root / "sk1" / "references"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / "note.md").write_text("note", encoding="utf-8")

    first = skills_lib.scan_skills()
    assert first[0].name == "sk1"
    base_files = set(first[0].files)
    assert "references/note.md" in base_files

    # 往已存在的 references/ 内部加文件：只改 references 目录 mtime，
    # 不动 sk1 目录自身 mtime / SKILL.md —— 廉价签名不变
    (ref / "note2.md").write_text("note2", encoding="utf-8")

    monkeypatch.setattr(skills_lib, "_FULL_CHECK_INTERVAL_S", 60.0)
    cached = skills_lib.scan_skills()
    assert set(cached[0].files) == base_files  # 热路径未重扫，深层变更不可见

    monkeypatch.setattr(skills_lib, "_FULL_CHECK_INTERVAL_S", 0.0)
    refreshed = skills_lib.scan_skills()
    assert set(refreshed[0].files) != base_files  # 周期全量校验检出新文件


# ==========================================================================
# 技能 Bug 3：prune_distilled 接活（每 20 轮 _finalize 后台执行）
# ==========================================================================

class _Scripted(BaseLLMAdapter):
    model = "scripted"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="ok", model=self.model)


def test_finalize_periodically_prunes_distilled(monkeypatch):
    from app.agent_engine import ToolAgent

    engine = ToolAgent(llm_adapter=_Scripted(), api_key="x", echo=False,
                       enable_planning=False)

    calls = {"n": 0}

    def _fake_prune(*a, **kw):
        calls["n"] += 1
        return 0

    async def _noop_distill(*a, **kw):
        return None

    monkeypatch.setattr(skills_lib, "prune_distilled", _fake_prune)
    monkeypatch.setattr(engine, "_distill_memories", _noop_distill)
    engine._task_count = 19  # 下一次 finalize = 第 20 轮 → 触发维护

    state = SynapseState(thread_id="t-prune", messages=[], max_steps=10)

    async def scenario():
        engine._finalize("t-prune", state)
        for _ in range(20):  # 让 create_task + to_thread 完成
            await asyncio.sleep(0.05)
            if calls["n"]:
                break

    asyncio.run(scenario())
    assert calls["n"] == 1
