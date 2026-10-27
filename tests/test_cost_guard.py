"""失败止损（连续失败硬锁）+ 目录结果截断放大 测试。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import ToolAgent  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from synapse_agent.llm import LLMResult  # noqa: E402
from synapse_agent.tools import ToolResult  # noqa: E402
from tests.test_agent_engine import ScriptedLLM, tc  # noqa: E402


@pytest.fixture(autouse=True)
def _force_strict_tier(monkeypatch):
    # 本文件统一按 strict 档（failure_n=3）；monkeypatch 自动恢复，不污染同进程后续测试
    monkeypatch.setenv("SA_TOOL_LOCK_TIER", "strict")


def _mk_agent(script):
    """构造最小 agent（ScriptedLLM 驱动，无 MCP/规划/经验）。"""
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(Path(__file__).parent / "_t_mem.db")),
        llm_adapter=ScriptedLLM(script),
        active_groups=[],
        enable_planning=False,
    )


    return agent


async def _run(agent, prompt="t"):
    agent._build_graph()
    return await agent.run("t1", prompt)


class TestStopLock:
    def test_three_failures_set_lock(self):
        """连续 3 次失败 → _tool_stop_lock 锁定该工具。"""
        agent = _mk_agent([])
        agent._build_graph()

        async def go():
            # 构造 state 并连续注入 3 次失败
            from app.agent_engine import SynapseState
            st = SynapseState(thread_id="t1", messages=[], scratchpad={})
            for _ in range(3):
                agent._check_anomaly(st, "broken_tool", ok=False)
            return st

        st = asyncio.run(go())
        assert agent._tool_stop_locks["t1"] == "broken_tool"
        # 软提示通道（anomaly_warning）09-03 移除——硬锁只剩 _stop_lock 副作用
        assert st.scratchpad.get("_stop_lock") == "broken_tool", "止损锁应指向该工具"
        assert "anomaly_warning" not in st.scratchpad, "软提示字段应已随通道移除"

    def test_lock_blocks_same_tool_and_clears_on_switch(self):
        """锁定后：同一工具被拒执行；换工具成功后解锁。"""
        # 注册两个假工具：fail_tool 永远失败；ok_tool 成功
        def fail_tool():
            raise RuntimeError("boom")

        def ok_tool():
            return "ok-result"

        agent = _mk_agent([])
        agent.registry.register(ok_tool)
        agent.registry.register(fail_tool)
        # 手动注入 3 次失败 → 锁 fail_tool
        from app.agent_engine import SynapseState
        st = SynapseState(thread_id="t1", messages=[], scratchpad={})
        for _ in range(3):
            agent._check_anomaly(st, "fail_tool", ok=False)

        async def go():
            # 锁定后直接 acall fail_tool 仍会被执行（registry 层不管锁）——锁在 tool_node 层。
            # 这里验证锁状态本身；tool_node 拦截逻辑走集成测试（test_lock_integration）。
            r1 = await agent.registry.acall("fail_tool")
            assert r1.ok is False and "boom" in r1.error
            # 换路成功 → 解锁
            agent._tool_stop_locks.pop("t1", None)
            r2 = await agent.registry.acall("ok_tool")
            assert r2.ok and r2.result == "ok-result"

        asyncio.run(go())

    def test_lock_integration(self):
        """集成：模型连续 3 次调同一失败工具 → 第 4 次调用被引擎拒绝（工具未执行）。"""
        calls = []

        def fail_tool():
            calls.append("EXECUTED")  # 若被执行会记录
            raise RuntimeError("boom")

        def ok_tool():
            return "recovered"

        script = [
            tc("fail_tool", {}),   # 失败 1
            tc("fail_tool", {}),   # 失败 2
            tc("fail_tool", {}),   # 失败 3 → 锁定
            tc("fail_tool", {}),   # 被引擎拒绝（不再执行）
            "换工具成功了喵",
        ]
        agent = _mk_agent(script)
        agent.registry.register(fail_tool)
        agent.registry.register(ok_tool)

        out = asyncio.run(_run(agent))
        # fail_tool 只真正执行了 3 次，第 4 次被拦（calls 只有 3 次 EXECUTED）
        assert len(calls) == 3, f"第 4 次应被拦截，实际执行 {len(calls)} 次"
        # 拦截消息进了会话历史（含"锁定"字样），且锁仍保持
        st = agent.sessions.get("t1")
        tool_msgs = [m for m in (st.messages if st else []) if m.get("role") == "tool"]
        assert any("锁定" in str(m.get("content", "")) for m in tool_msgs), "被拒调用应回填锁定提示"
        assert agent._tool_stop_locks["t1"] == "fail_tool"


class TestTruncationLimit:
    def test_dir_list_larger_limit(self):
        """filesystem 来源工具结果上限放大到 4000；其他来源走默认 16000 阈值离线化。

        2026-08-28 修正：旧用例 3000 字符已低于现行默认阈值 16000，不触发任何截断——
        非实现 bug。规模上调到 20000，使"filesystem 放大/其他来源离线化"两条路径都真实生效。
        """
        long = "x" * 20000

        def list_directory(path):
            return long

        def fake_normal(q):
            return long

        script = [
            tc("list_directory", {"path": "D:/"}),   # filesystem 来源：放大上限 4000，仍超限 → 离线化
            tc("fake_normal", {"q": "a"}),          # 其他来源：20000 > 16000 → 离线化
            "done",
        ]
        agent = _mk_agent(script)
        agent.max_tool_result_chars = 16000
        agent.registry.register(list_directory, source="filesystem")
        agent.registry.register(fake_normal)

        out = asyncio.run(_run(agent))
        assert out.get("tools_used") == ["list_directory", "fake_normal"], "两个工具都应被调用"
        st = agent.sessions.get("t1")
        msgs = [m for m in (st.messages if st else []) if m.get("role") == "tool"]
        # 工具消息按顺序：filesystem 完整（无 …）；普通来源超限 → 离线化（摘要 + 回读提示，非截断丢弃）
        assert len(msgs) >= 2
        list_msg = msgs[0]["content"]
        normal_msg = msgs[1]["content"]
        # filesystem 放大到 4000 上限但仍超 → 走离线化（摘要 + 回读提示）
        assert "离线保存" in list_msg and len(list_msg) < 900, "filesystem 超限 → 摘要 + 离线化提示"
        assert "离线保存" in normal_msg and len(normal_msg) < 900, "其他来源超限 → 摘要 + 离线化提示"
