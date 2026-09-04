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


