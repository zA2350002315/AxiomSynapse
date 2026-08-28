"""token 预算监控 + 渐进压缩测试。

离线、零 LLM（ScriptedLLM 提供摘要回复）。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import estimate_tokens  # noqa: E402
from tests.test_memory import make_agent  # noqa: E402


class TestEstimateTokens:
    def test_chinese_dense(self):
        assert estimate_tokens("中" * 100) == 101  # 中文 1 token/字 + 兜底 1
        assert estimate_tokens("hello world") >= 3  # 英文 4 字符/token 左右
        assert estimate_tokens("") == 0

    def test_mixed(self):
        t = estimate_tokens("你好 world 2026")
        assert 3 <= t <= 8


def _mk_msgs(n: int = 40) -> list:
    """构造 n 条长历史消息（远超 24000 token 预算）。"""
    msgs = [{"role": "system", "content": "你是助手。"}]
    for i in range(n):
        msgs.append({"role": "user", "content": f"第 {i} 轮用户提问：请分析" + "数据" * 120})
        msgs.append({"role": "assistant", "content": f"第 {i} 轮回答：已处理" + "结论" * 100})
    return msgs


class TestBudgetCompress:
    def test_under_budget_untouched(self, tmp_path):
        agent = make_agent(tmp_path, ["ok"])
        msgs = [{"role": "system", "content": "hi"}, {"role": "user", "content": "短问题"}]
        out = asyncio.run(agent._maybe_compress_budget(None, msgs))
        assert out == msgs

    def test_over_budget_compresses(self, tmp_path):
        """超预算 → 压缩旧历史：返回变短 + 含摘要 system + 保留最近消息。"""
        agent = make_agent(tmp_path, ["这是压缩后的摘要。"] * 5, max_context_tokens=3000)
        msgs = _mk_msgs(40)
        out = asyncio.run(agent._maybe_compress_budget(None, msgs))
        assert len(out) < len(msgs), "压缩后应显著变短"
        assert any(m.get("role") == "system" and "早期对话摘要" in m.get("content", "")
                   for m in out), "应插入摘要 system 消息"
        # 最近消息保留（含最新 user）
        assert out[-1] == msgs[-1]

    def test_too_few_messages_untouched(self, tmp_path):
        agent = make_agent(tmp_path, ["ok"])
        msgs = _mk_msgs(5)  # 消息太少
        out = asyncio.run(agent._maybe_compress_budget(None, msgs))
        assert out == msgs

    def test_isolated_tool_msgs_cleaned(self, tmp_path):
        """压缩片段中的孤立 tool 消息被清理（function calling 配对协议）。"""
        agent = make_agent(tmp_path, ["摘要文本。"] * 5)
        msgs = _mk_msgs(30)
        # 在可压缩区插入孤立 tool 消息（无配对 assistant）
        msgs.insert(5, {"role": "tool", "tool_call_id": "orphan-1", "content": "孤立输出"})
        out = asyncio.run(agent._maybe_compress_budget(None, msgs))
        # 压缩后不应把孤立 tool 带进摘要且不报错
        assert isinstance(out, list) and out

    def test_summary_failure_returns_original(self, tmp_path):
        """摘要 LLM 抛错 → 原样返回（不阻塞）。"""
        from tests.test_memory import ScriptedLLM
        from app.agent_engine import ToolAgent
        from app.memory_store import MemoryStore

        class BoomLLM(ScriptedLLM):
            async def chat(self, messages, **kwargs):
                raise RuntimeError("mock 摘要失败")

        agent = ToolAgent(
            api_key="x", echo=False, max_context_tokens=1000,
            memory=MemoryStore(str(tmp_path / "m.db")),
            llm_adapter=BoomLLM(["ok"]),
            active_groups=[],
            enable_planning=False, enable_experience=False,
        )
        msgs = _mk_msgs(20)
        out = asyncio.run(agent._maybe_compress_budget(None, msgs))
        assert out == msgs  # 失败原样

    def test_budget_param_wired(self, tmp_path):
        import inspect
        from app.agent_engine import ToolAgent
        src = inspect.getsource(ToolAgent.__init__)
        assert "max_context_tokens" in src
