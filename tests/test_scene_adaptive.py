"""场景自适应（系统1/2）测试：scene_hint=dialogue 跳过规划，PLANNER_PROMPT 对话型指引。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent_engine  # noqa: E402
from app.agent_engine import ToolAgent  # noqa: E402
from tests.test_agent_engine import tc  # noqa: E402


class TestSceneAdaptive:
    def test_scene_hint_param_registered(self):
        import inspect

        import app.graph_runtime
        import app.graph_runtime.nodes as gr_nodes
        sig = inspect.signature(ToolAgent.__init__)
        assert "scene_hint" in sig.parameters
        # planner 跳过逻辑已外置到 graph_runtime.build_graph（self -> agent）
        # nodes 已拆为包，inspect.getsource 只返回 __init__.py，改为聚合包内全部 .py 源码
        _nodes_dir = Path(gr_nodes.__file__).resolve().parent
        _nodes_src = "".join(p.read_text(encoding="utf-8") for p in sorted(_nodes_dir.glob("*.py")))
        src = inspect.getsource(agent_engine) + inspect.getsource(app.graph_runtime) + _nodes_src
        assert ("self.scene_hint == \"dialogue\"" in src
                or 'agent.scene_hint == "dialogue"' in src
                or 'ctx.scene_hint == "dialogue"' in src)  # planner 跳过逻辑

    def test_scene_hint_dialogue_skips_planning(self):
        """dialogue 场景：planner 直接跳过（零 LLM 调用），工具照常执行。"""
        from tests.test_agent_engine import ScriptedLLM

        calls = []

        def long_blob(size: int = 2000) -> str:
            """返回超长文本。Args:\n        size: 长度。"""
            return "z" * size

        engine = ToolAgent(
            llm_adapter=ScriptedLLM([tc("long_blob", {"size": 10}), "完成"]),
            api_key="x", echo=False,
            enable_planning=True,   # planner 在入口
            scene_hint="dialogue",  # 但 dialogue 场景直接跳过规划,
        )
        engine.registry.register(long_blob)
        engine._build_graph()

        orig_chat = engine.router.chat

        async def spy_chat(messages, **kwargs):
            system = messages[0]["content"] if messages else ""
            if "任务规划器" in system:
                calls.append("planner_called")
            return await orig_chat(messages, **kwargs)

        engine.router.chat = spy_chat  # type: ignore[method-assign]
        r = asyncio.run(engine.run("sa1", "帮我查订单"))
        assert r.get("reply")
        assert "planner_called" not in calls  # 对话型：planner 的 LLM 调用被跳过

    def test_scene_hint_none_keeps_adaptive_prompt(self):
        """默认（None）：PLANNER_PROMPT 含对话型指引，LLM 自适应判断。"""
        assert "多轮对话型任务" in agent_engine.PLANNER_PROMPT
        assert "客服/支持/销售/咨询" in agent_engine.PLANNER_PROMPT

