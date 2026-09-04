"""上下文工程测试：超长工具输出离线化 + read_tool_output 回读。

离线、零 LLM；超长输出由测试专用 mock 工具产生（code_exec 沙箱子进程在测试环境不可用）。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.tools_builtin import read_tool_output  # noqa: E402
from tests.test_agent_engine import tc  # noqa: E402
from tests.test_memory import make_agent  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_workdir(tmp_path, monkeypatch):
    """离线文件落 pytest 临时目录（sandbox._workdir 读 SA_WORKDIR），不污染真实 workspace。"""
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    yield
    monkeypatch.delenv("SA_WORKDIR", raising=False)


def long_blob(size: int = 2000) -> str:
    """返回超长文本。Args:\n        size: 长度。"""
    return "z" * size


def _run_with_capture(tmp_path, size: int):
    """mock LLM 调 long_blob → 捕获全部 messages（含 tool 消息）。"""
    seen = []

    def capture(messages):
        seen.append(list(messages))

    agent = make_agent(tmp_path, [
        tc("long_blob", {"size": size}),
        "执行完成",
    ], on_messages=capture)
    agent.registry.register(long_blob)
    asyncio.run(agent.run("off1", "跑一下"))
    return agent, [m for batch in seen for m in batch]


class TestToolOffload:
    """工具输出离线化：阈值 agent_engine.max_tool_result_chars（默认 16000）。

    2026-08-28 修正：旧用例用 2000/5000 字符，已低于现行 16000 阈值故不触发——
    非实现 bug。测试规模统一上调到 20000+ 以覆盖真实离线化路径。
    """
    def test_long_output_offloaded(self, tmp_path):
        """>800 字符输出 → 上下文为摘要+提示，完整内容落盘 tool_outputs/。"""
        agent, messages = _run_with_capture(tmp_path, 20000)
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert tool_msgs, f"应有 tool 消息（实际 roles: {[m.get('role') for m in messages]}）"
        body = tool_msgs[0]["content"]
        assert "[完整输出 20000 字符已离线保存" in body  # 摘要替换而非截断丢弃
        assert "read_tool_output" in body
        # 落盘
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt")) if out_dir.exists() else []
        assert files, "tool_outputs 应有离线文件"
        assert len(files[0].read_text(encoding="utf-8")) >= 20000  # 完整保存

    def test_short_output_not_offloaded(self, tmp_path):
        """小输出不进离线通道。"""
        _, messages = _run_with_capture(tmp_path, 10)
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert tool_msgs
        assert "离线保存" not in tool_msgs[0]["content"]

    def test_read_tool_output_roundtrip(self, tmp_path):
        """read_tool_output 回读全文并标记不可信数据。"""
        agent, _ = _run_with_capture(tmp_path, 20000)
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt"))
        assert files
        # 单段上限 20000（默认 limit=8000，需显式给到上限才能一次读全）
        text = read_tool_output(files[0].name, limit=20000)
        assert "z" * 20000 in text  # 完整回读
        assert "<untrusted_data>" in text  # 外部数据隔离标记

    def test_read_tool_output_path_traversal_blocked(self, tmp_path):
        out = read_tool_output("../../.env")
        assert "非法路径" in out

    def test_read_tool_output_missing(self, tmp_path):
        out = read_tool_output("no-such-file.txt")
        assert "文件不存在" in out

    def test_read_tool_output_not_reoffloaded(self, tmp_path):
        """递归防护：read_tool_output 读回的超长内容不再触发离线化（防死循环），
        且 20k 以内全文进上下文（修复：此前 800 截断导致完整内容读不回）。"""
        _, _ = _run_with_capture(tmp_path, 20000)
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt"))
        assert files
        seen2 = []

        def cap2(msgs):
            seen2.append(list(msgs))

        agent2 = make_agent(tmp_path, [
            tc("read_tool_output", {"file_name": files[0].name}),
            "完成",
        ], on_messages=cap2, max_context_tokens=10 ** 9)
        asyncio.run(agent2.run("off2", "读回"))
        tool_msgs = [m for batch in seen2 for m in batch if m.get("role") == "tool"]
        assert tool_msgs
        body = tool_msgs[0]["content"]
        assert "离线保存" not in body  # 豁免：不再二次离线
        assert "z" * 3900 in body  # 默认段 4000 字符全文进上下文（2026-08-29 页减半）

    def test_read_tool_output_pagination(self, tmp_path):
        """分页：大文件一次读一段，offset 续读直到读完整个文件。"""
        _, _ = _run_with_capture(tmp_path, 20000)
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt"))
        assert files
        fname = files[0].name
        # 20000 字符 / 单段 4000 → 需五段（0-4000, 4000-8000, 8000-12000, 12000-16000, 16000-20000）
        r1 = read_tool_output(fname)
        assert "本段 0-4000" in r1
        assert "offset=4000 继续读" in r1
        assert "z" * 3990 in r1
        r3 = read_tool_output(fname, offset=16000)
        assert "本段 16000-20000" in r3
        assert "继续读" not in r3  # 已读完
        assert len(r1) + len(r3) >= 8000 + 60  # 内容 + 两段头部

    def test_read_tool_output_offset_beyond_end(self, tmp_path):
        """offset 超出文件末尾 → 明确提示无内容，不报错。"""
        _, _ = _run_with_capture(tmp_path, 20000)
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt"))
        assert files
        out = read_tool_output(files[0].name, offset=50000)  # 文件 20000 字符
        assert "已超出文件末尾" in out

    def test_read_tool_output_limit_capped(self, tmp_path):
        """单段上限 20k：异常大 limit 被 cap，不撑爆上下文。"""
        _, _ = _run_with_capture(tmp_path, 20000)
        out_dir = Path(tmp_path) / "tool_outputs"
        files = list(out_dir.glob("*.txt"))
        assert files
        out = read_tool_output(files[0].name, limit=100000)
        assert "本段 0-20000" in out  # cap 到 20k 单段上限
        assert len(out) < 21000  # 不会真的返回 10 万字符

    def test_registered(self, tmp_path):
        # 注册面已收敛：read_tool_output 由 register_builtin_tools 批量注册，断言其在注册集中
        from synapse_agent.tools import ToolRegistry
        from app.tools_builtin import register_builtin_tools
        names = register_builtin_tools(ToolRegistry(name="selftest"))
        assert "read_tool_output" in names
        from app import agent_engine
        # 2026-08-28 SYSTEM_PROMPT 升级 V2（docs/SYSTEM_PROMPT_V2.md），原 7.5 段已合并至第三章
        assert "〇、环境事实" in agent_engine.SYSTEM_PROMPT or "上下文" in agent_engine.SYSTEM_PROMPT
