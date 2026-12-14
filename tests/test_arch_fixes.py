"""架构漏洞修复验证：① 会话并发锁 ③ 中途落盘 ④ 沙箱逃逸面。"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from tests.test_memory import ScriptedLLM  # noqa: E402


def make_agent(tmp_path, script, **kw):
    from app.agent_engine import ToolAgent
    from app.memory.store import MemoryStore

    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=ScriptedLLM(script),
        active_groups=[],
        enable_planning=False,
        **kw,
    )
    agent._build_graph()

    @agent.registry.tool
    def noop_step(mark: str = "") -> str:
        """测试用空工具。Args:\n        mark: 标记。"""
        return f"step-ok-{mark}"

    return agent


def _tool_call(cid: str, name: str, args: dict) -> dict:
    return {"id": cid, "function": {"name": name, "arguments": json.dumps(args)}}


# ============================================================================
# ① 会话并发锁
# ============================================================================
class TestThreadLock:
    def test_same_thread_serialized(self, tmp_path):
        """同 thread 并发 run：串行执行，脚本不交错、reply 各自正确。"""
        # 脚本队列：[A-tool, A-final, B-tool, B-final]
        # 锁生效 → A 依次消耗 1-2，B 消耗 3-4；无锁 → B 会抢到 "A-final" 提前结束
        script = [
            _tool_call("c1", "noop_step", {"mark": "a"}),
            "A-final",
            _tool_call("c2", "noop_step", {"mark": "b"}),
            "B-final",
        ]
        agent = make_agent(tmp_path, script)

        async def _run():
            r1, r2 = await asyncio.gather(
                agent.run("t-same", "任务A"),
                agent.run("t-same", "任务B"),
            )
            return r1, r2

        r1, r2 = asyncio.run(_run())
        assert (r1.get("reply") or "").strip() == "A-final", r1
        assert (r2.get("reply") or "").strip() == "B-final", r2
        # 两个 user 消息都进历史，顺序 = 提交顺序
        users = [m["content"] for m in agent.sessions["t-same"].messages
                 if m.get("role") == "user"]
        assert users == ["任务A", "任务B"], users

    def test_diff_thread_run_in_parallel(self, tmp_path):
        """不同 thread 并发 run：互不阻塞、各自完成（不等对方）。"""
        script = ["XA", "XB"]  # 每线程消耗 1 条
        agent = make_agent(tmp_path, script * 10)

        async def _run():
            r1, r2 = await asyncio.gather(
                agent.run("tA", "A"),
                agent.run("tB", "B"),
            )
            return r1, r2

        r1, r2 = asyncio.run(_run())
        # 两条回复取自共享脚本队列，asyncio.gather 的消费顺序不确定，
        # 断言「各自完成且回复互补」，不耦合到 XA/XB 的分配顺序。
        replies = {(r.get("reply") or "").strip() for r in (r1, r2)}
        assert replies == {"XA", "XB"}, (r1, r2)

    def test_lock_for_returns_same_instance(self, tmp_path):
        agent = make_agent(tmp_path, ["x"] * 3)
        assert agent._lock_for("t1") is agent._lock_for("t1")
        assert agent._lock_for("t1") is not agent._lock_for("t2")


# ============================================================================
# ③ 中途落盘（每 5 步持久化一次）
# ============================================================================
class TestMidwayPersist:
    def test_midway_persist_fires_on_long_run(self, tmp_path, monkeypatch):
        """>5 步的工具任务：中途落盘触发（saver.save 被调用多次）。"""
        script = [_tool_call(f"c{i}", "noop_step", {"mark": str(i)}) for i in range(1, 7)]
        script.append("done")
        agent = make_agent(tmp_path, script)

        saves = []

        async def _fake_save(tid, state):
            saves.append(tid)

        monkeypatch.setattr(agent.saver, "save", _fake_save)
        r = asyncio.run(agent.run("t-mid", "跑 6 步"))
        assert "done" in (r.get("reply") or "")
        # 中途（step_count=5 时一次）+ finalize（一次）→ ≥2 次落盘
        assert len(saves) >= 2, f"应中途落盘 + 最终落盘，实际 {len(saves)} 次: {saves}"
        assert saves[0] == "t-mid"

    def test_short_run_no_midway(self, tmp_path, monkeypatch):
        """≤5 步任务：仅 finalize 落盘一次（不触发中途）。"""
        script = [_tool_call("c1", "noop_step", {"mark": "1"}), "done"]
        agent = make_agent(tmp_path, script)
        saves = []
        monkeypatch.setattr(agent.saver, "save",
                            lambda tid, state: saves.append(tid))
        r = asyncio.run(agent.run("t-short", "跑 1 步"))
        assert "done" in (r.get("reply") or "")
        assert len(saves) == 1, f"短任务只该 finalize 落盘，实际 {len(saves)}"


# ============================================================================
# ④ 沙箱逃逸面
# ============================================================================
class TestSandboxEscape:
    """Python 沙箱经典绕过面：全部应被 scan 拒绝。"""

    @pytest.mark.parametrize("code", [
        'getattr(__builtins__, "open")("x", "w")',           # getattr 动态取
        'setattr(os, "system", 1)',                          # setattr 污染
        '().__class__.__base__.__subclasses__()',            # subclasses 链
        'type([]).__mro__',                                  # mro 属性
        '(lambda: 1).__globals__',                           # 函数命名空间
        'def f(): pass\nf.func_globals',                     # func_globals
        '().__reduce__()',                                   # 反序列化逃逸
        'import subprocess\nsubprocess.run("dir")',          # 危险模块
        'from socket import socket',                         # from 导入
        'type("X", (), {})',                                 # type 三参建类
        'dir(__builtins__)',                                 # 探索
        'vars(__builtins__)',                                # 探索
        'Popen("dir")',                                      # Popen 直呼
        'import importlib\nimportlib.import_module("subprocess")',  # 动态导入
        'breakpoint()',                                      # 交互挂起
        'exec("open(1)")',                                   # 动态执行（原有）
        '().__class__.__base__',                             # __base__ 单数
    ])
    def test_escape_blocked(self, code):
        from app.infra.sandbox import scan
        assert scan(code) is not None, f"应拦截: {code}"

    @pytest.mark.parametrize("code", [
        'print("hello")',
        'from pathlib import Path\nPath("a.txt").write_text("x")',
        'import json\nd = json.loads("{}")',
        'x = [1, 2, 3]\ns = sum(x)',
        'type(x) is int',
        'obj.__class__',                                     # 单取类型本身（非逃逸末端）
    ])
    def test_legit_code_allowed(self, code):
        from app.infra.sandbox import scan
        assert scan(code) is None, f"应放行: {code}"
