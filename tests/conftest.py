"""pytest 全局 fixture：隔离会话持久化库等运行时状态，防测试间串台。"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_checkpoint_db(tmp_path, monkeypatch):
    """把 ToolAgent 默认 SQLite checkpoint 库隔离到本次测试临时目录。

    SQLite 会话持久化（multi-day）默认写项目根 synapse_checkpoints.db；
    测试若共用它会跨测试恢复串台（同 thread_id 的历史状态污染后续断言）。
    """
    from app import agent_engine

    monkeypatch.setattr(agent_engine, "_DEFAULT_CHECKPOINT_DB", str(tmp_path / "cp.db"))
    yield


@pytest.fixture(autouse=True)
def _isolate_synapses_db(tmp_path, monkeypatch):
    """把学习层 synapses.json 隔离到本次测试临时目录。

    未显式 patch 的测试一旦触发 credit/synapses 写路径（如 analyze_trajectory 失败
    归因、reinforce_success 路径固化），会把 τ-bench/mock 特征指纹写进生产
    synapses.json，污染 M2 捷径注入（曾实测发生）。统一在单一卡点隔离。
    """
    from app import synapses as syn

    monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses.json")
    # 状态是模块级全局且 _load() 一次性缓存：不清空的话，测试会带着从生产
    # synapses.json 加载的旧数据跑，甚至把生产数据写回临时路径之外的角落。
    monkeypatch.setattr(syn, "_WEIGHTS", {})
    monkeypatch.setattr(syn, "_DECISIONS", {})
    monkeypatch.setattr(syn, "_LAST_SWITCH", {})
    monkeypatch.setattr(syn, "_PATH_STATS", {})
    monkeypatch.setattr(syn, "_SEEN", set())
    monkeypatch.setattr(syn, "_LOADED", True)  # 阻断对生产 DB_PATH 的隐式加载
    yield
