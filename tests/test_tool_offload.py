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
    """mock LLM 调 long_blob → 捕获全部 messages（含 tool 消息）。

    2026-09-11 修复：用唯一 thread_id 避免跨测试会话恢复污染——
    旧版固定 "off1"，SQLite saver 共享默认 checkpoint.db，前序测试残留的
    会话状态会被恢复，工具结果走缓存/历史而非重新执行，offload 不触发。
    """
    seen = []
    tid = f"off_{id(tmp_path)}_{size}"

    def capture(messages):
        seen.append(list(messages))

    agent = make_agent(tmp_path, [
        tc("long_blob", {"size": size}),
        "执行完成",
    ], on_messages=capture, max_tool_result_chars=16000)
    agent.registry.register(long_blob)
    agent.sessions.pop(tid, None)
    asyncio.run(agent.run(tid, "跑一下"))
    return agent, [m for batch in seen for m in batch]


class TestToolOffload:
    """工具输出离线化：显式设置 agent_engine.max_tool_result_chars=16000。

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
        tid2 = f"off2_{id(tmp_path)}"
        agent2.sessions.pop(tid2, None)
        asyncio.run(agent2.run(tid2, "读回"))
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
        from app.models.prompts import SYSTEM_PROMPT
        # V3 提示词（2026-09-07）：包含环境事实和新能力说明
        assert "环境事实" in SYSTEM_PROMPT or "上下文" in SYSTEM_PROMPT
        assert "RAG" in SYSTEM_PROMPT or "多智能体" in SYSTEM_PROMPT  # V3 新增能力


# ---------------------------------------------------------------------------
# 幽灵工具回归护栏（2026-09-05）：read_text_file 未注册却被系统提示/工具引导引用，
# 模型照做吃 Unknown tool 错误白烧轮次。锁三点：提示词零引用、引导指向真实工具、
# read_file_lines 与 read_tool_output 同享离线化豁免。
# ---------------------------------------------------------------------------
_GHOST_FILE_TOOLS = ("read_text_file", "list_directory", "read_media_file",
                     "list_allowed_directories")


def test_prompts_never_guide_to_unregistered_file_tools():
    """系统提示与拒绝挽留文案不得教模型调用未注册的文件工具。

    9/2 文件工具收编为内建（grep_code/read_file_lines/read_tool_output）后，
    prompts 仍残留 MCP 时代工具名（read_text_file 等）——它们默认不注册，
    模型照做只会吃到 Unknown tool 错误。默认注册面必须与提示词一致。
    """
    from app.models import prompts
    for ghost in _GHOST_FILE_TOOLS:
        assert ghost not in prompts.REFUSAL_NUDGE, f"REFUSAL_NUDGE 仍引导幽灵工具 {ghost}"
    assert "read_file_lines" in prompts.REFUSAL_NUDGE  # 已改为真实工具


def test_grep_code_guides_to_real_tool():
    """grep_code 的返回头与 docstring 引导 read_file_lines（真实注册），而非幽灵。"""
    import inspect
    from app.tools_builtin import grep_code
    doc = inspect.getdoc(grep_code) or ""
    assert "read_file_lines" in doc
    for ghost in _GHOST_FILE_TOOLS:
        assert ghost not in doc, f"grep_code docstring 仍引导幽灵工具 {ghost}"


def test_registered_tools_cover_all_prompt_referenced_readers():
    """提示词引用的读类工具名 ⊆ 实际注册工具集（防新幽灵）。"""
    from app.tools_builtin import register_builtin_tools
    from app.models import prompts
    from app import agent_engine
    from synapse_agent.tools import ToolRegistry
    reg = ToolRegistry(name="selftest2")
    names = set(register_builtin_tools(reg))
    for n in ("grep_code", "read_file_lines", "read_tool_output", "glob_files"):
        assert n in names, f"{n} 应注册但缺失——提示词却引用它"
    assert "read_text_file" not in names  # 幽灵确认：注册表里根本没有


def test_read_file_lines_default_limit_is_200():
    """代码阅读轮次减半：默认一次读 200 行（原 50），且上限仍 200。"""
    from app.tools_builtin import read_file_lines
    import inspect
    sig = inspect.signature(read_file_lines)
    assert sig.parameters["limit"].default == 200


def test_read_file_lines_output_not_offloaded_when_over_cap(tmp_path):
    """read_file_lines 与 read_tool_output 同享离线化豁免：大窗口输出不落盘再回读。

    修复前：read_file_lines 一次读 200 行 × 240 字符/行 ≈ 48k 超 16000 阈值 → 被离线化，
    定点直读退化成"落盘再读"绕路。修复后豁免名单含 read_file_lines。
    用真实工具 + 真实大文件验证（注册 mock 会被真实工具名占用）。
    """
    seen = []

    def cap(msgs):
        seen.append(list(msgs))

    # 真实大文件：300 行 × 90 字符 → read_file_lines 默认返回 200 行 ≈ 20k+，
    # 落在 16000（离线化阈值）与 25000（豁免兜底截断）之间——若被离线化必触发，
    # 豁免后则应完整进上下文。
    big = tmp_path / "big_file.py"
    big.write_text("\n".join(f"line{i:04d}-" + ("x" * 78) for i in range(1, 301)),
                   encoding="utf-8")
    abs_path = str(big)  # 绝对路径（read_file_lines 相对路径基于项目根，非工作区）

    agent = make_agent(tmp_path, [
        tc("read_file_lines", {"path": abs_path}),  # 默认 limit 200
        "完成",
    ], on_messages=cap, max_tool_result_chars=16000)
    tid = f"rfl_{id(tmp_path)}"
    agent.sessions.pop(tid, None)
    asyncio.run(agent.run(tid, "读大文件"))
    tool_msgs = [m for batch in seen for m in batch if m.get("role") == "tool"]
    assert tool_msgs
    body = tool_msgs[0]["content"]
    assert "离线保存" not in body, "read_file_lines 定点读不应被离线化"
    assert "line0001-" in body and "line0200-" in body  # 完整 200 行进上下文
    assert len(body) > 15000  # 全量而非 600 字符摘要

    # 对照：非豁免工具超长仍离线化（证明豁免名单生效而非阈值失效）
    _, msgs2 = _run_with_capture(tmp_path, 20000)
    t2 = [m for m in msgs2 if m.get("role") == "tool"]
    assert "离线保存" in t2[0]["content"]
