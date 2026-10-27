"""并行工具调用测试：一次 LLM 输出多 tool_calls → 整批并发执行。

离线、零 LLM（mock 多调用）；验证协议配对、敏感退化串行、sanitize 多调用。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import ToolAgent  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from synapse_agent import LLMResult  # noqa: E402
from tests.test_agent_engine import ScriptedLLM, tc  # noqa: E402


def make_multi_agent(tmp_path, script, **kw):
    class MultiLLM(ScriptedLLM):
        async def chat(self, messages, **kwargs):
            item = self._script.pop(0) if self._script else "（脚本用尽）"
            if isinstance(item, list):  # 多 tool_calls（并行场景）
                return LLMResult(content="", model=self.model, tool_calls=item)
            if isinstance(item, dict) and "function" in item:
                return LLMResult(content="", model=self.model, tool_calls=[item])
            return LLMResult(content=item, model=self.model)

    engine = ToolAgent(
        llm_adapter=MultiLLM(script), api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        enable_planning=False,
        **kw,
    )

    @engine.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:\n        city: 城市名。"""
        return {"city": city, "temp_c": 26}

    @engine.registry.tool
    def always_fail(why: str) -> dict:
        """总是失败（空产出）的工具，用于空产出计数回归。"""
        raise RuntimeError(why)

    engine._build_graph()
    return engine


def _tool_msgs(engine, thread="t"):
    st = engine.sessions.get(thread)
    return [m for m in (st.messages if st else []) if m.get("role") == "tool"]


class TestParallelTools:
    def test_multi_calls_executed_in_one_round(self, tmp_path):
        """一次 LLM 返回 2 个 tool_calls → 两条 tool 消息都产生（并行执行）。"""
        engine = make_multi_agent(tmp_path, [
            [tc("get_weather", {"city": "深圳"}, cid="c1"),
             tc("get_weather", {"city": "北京"}, cid="c2")],
            "两个城市都查到了。",
        ])
        out = asyncio.run(engine.run("t", "查两个城市天气"))
        assert out.get("tools_used") == ["get_weather", "get_weather"]
        tool_msgs = _tool_msgs(engine)
        assert len(tool_msgs) == 2  # 两条 tool 响应
        assert tool_msgs[0]["tool_call_id"] == "c1"
        assert tool_msgs[1]["tool_call_id"] == "c2"
        assert "深圳" in tool_msgs[0]["content"]
        assert "北京" in tool_msgs[1]["content"]

    def test_sensitive_call_falls_back_to_serial(self, tmp_path):
        """含敏感工具（write_file）→ 退化串行：首个走审批挂起，剩余保留后续执行。"""
        engine = make_multi_agent(tmp_path, [
            [tc("write_file", {"path": "a.txt", "content": "x"}, cid="w1"),
             tc("get_weather", {"city": "上海"}, cid="w2")],
            "完成",
        ])
        out = asyncio.run(engine.run("t", "写文件并查天气"))
        # write_file 敏感 → default 模式挂起审批；get_weather 被保留（未执行）
        assert "write_file" not in (out.get("tools_used") or [])
        st = engine.sessions.get("t")
        assert st and st.scratchpad.get("_interrupt")  # 挂起等审批

    def test_sanitize_multi_call_paired(self, tmp_path):
        """sanitize：assistant 2 调用 + 2 tool 响应 → 全部保留。"""
        engine = make_multi_agent(tmp_path, [
            [tc("get_weather", {"city": "A"}, cid="a1"),
             tc("get_weather", {"city": "B"}, cid="a2")],
            "完成",
        ])
        asyncio.run(engine.run("t", "查"))
        st = engine.sessions["t"]
        # 人为模拟：删掉第二条 tool 消息（部分配对）→ sanitize 应删除整个 assistant 块
        msgs = st.messages
        # 找 assistant(tool_calls) 与其后 tool 消息
        for i, m in enumerate(msgs):
            if m.get("role") == "assistant" and m.get("tool_calls") and len(m["tool_calls"]) == 2:
                # 删除第二条 tool
                for j in range(i + 1, len(msgs)):
                    if msgs[j].get("role") == "tool" and msgs[j].get("tool_call_id") == "a2":
                        msgs.pop(j)
                        break
                break
        engine._sanitize_messages(st)
        assert not any(m.get("role") == "tool" for m in st.messages)  # 部分配对块被整体清理
        assert not any(m.get("role") == "assistant" and m.get("tool_calls") for m in st.messages)

    def test_parallel_empty_yields_accumulate(self, tmp_path):
        """并行批次内多个空产出工具：计数应累加（修复前分支快照从同一基线各自 +1、
        合并后写覆盖，计数永远停在 1，无法触发强制收尾）。"""
        engine = make_multi_agent(tmp_path, [
            [tc("always_fail", {"why": "x"}, cid="f1"),
             tc("always_fail", {"why": "y"}, cid="f2")],
            "收尾",
        ])
        asyncio.run(engine.run("t", "查"))
        st = engine.sessions["t"]
        assert st.scratchpad.get("_empty_yield_streak") == 2

    def test_wall_deadline_graceful_wrap(self, tmp_path, monkeypatch):
        """慢但每步都成功（绕过空产出计数）的长 run：墙钟上限到点应优雅收尾而非客户端超时。"""
        monkeypatch.setenv("SA_RUN_WALL_LIMIT", "0.000000001")
        loop = [tc("get_weather", {"city": "深圳"}, cid=f"c{i}") for i in range(50)]
        engine = make_multi_agent(tmp_path, loop)
        out = asyncio.run(engine.run("t", "查"))
        assert out.get("reply")
        assert "时间上限" in out["reply"]
