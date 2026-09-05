"""代码沙箱（ASI05）测试：code_exec 工具五类行为 + 敏感审批触发。"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent_engine import ToolAgent  # noqa: E402
from app.tools_builtin import code_exec  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from tests.test_agent_engine import ScriptedLLM, tc  # noqa: E402


def test_exec_normal():
    """正常执行：输出 + exit=0。"""
    r = code_exec("print(sum(range(10)))")
    assert r.startswith("exit=0")
    assert "45" in r


def test_exec_runtime_error():
    """运行时错误：exit=1 + 异常信息（traceback 合并进输出流）。"""
    r = code_exec("print(1/0)")
    assert "exit=1" in r
    assert "ZeroDivisionError" in r


def test_exec_blocked_import():
    """STRICT 安全策略：危险 import 被拦截（错误契约：sandbox_denied 结构化返回）。"""
    r = code_exec("import subprocess; print(1)")
    assert "sandbox_denied" in r
    assert "subprocess" in r


def test_exec_infinite_loop_scan():
    """预执行扫描：死循环被拦截（错误契约：sandbox_denied）。"""
    r = code_exec("while True: pass")
    assert "sandbox_denied" in r


def test_exec_timeout():
    """超时强杀：TimeoutError（错误契约——超时不再走字符串返回，raise 带退出语义）。"""
    with pytest.raises(TimeoutError, match="超时"):
        code_exec("import time; time.sleep(5); print('late')", timeout=2)


def test_exec_sensitive_triggers_approval(tmp_path):
    """code_exec 在敏感名单 → 触发 HITL 审批挂起。"""
    from app.agent_engine import DEFAULT_SENSITIVE
    assert "code_exec" in DEFAULT_SENSITIVE

    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=ScriptedLLM([tc("code_exec", {"code": "print(1)"})]),
        active_groups=[],
        enable_planning=False,
    )
    agent._build_graph()
    out = asyncio.run(agent.run("t1", "帮我算个东西"))
    assert out.get("pending"), "code_exec 应触发审批挂起"
    call = out.get("tool_call") or {}
    assert call.get("action") == "code_exec"
