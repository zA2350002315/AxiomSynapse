"""验收测试路径：User Input → LLM Node(Mock 坏 JSON) → Router(检测报错) → Fixer → Tool → End

三个检查重点：
1. CoT 隔离 —— <thought> 只存在于 scratchpad['thinking_logs']，绝不混入主 messages；
2. Tool 校验 —— ToolRegistry 准确捕捉非法参数，产出结构化错误（字段名 + 原因）；
3. Checkpoint 恢复 —— 运行到一半（fixer 修复坏 JSON 后）手动暂停，用 MemoryCheckpointSaver
   按 thread_id 读取，恢复后无缝续跑，最终状态与一次跑完完全一致。
"""
import asyncio
import json

from synapse_agent import (
    BaseLLMAdapter,
    CoTProcessor,
    JSONFixerNode,
    LLMResult,
    LLMRouter,
    MemoryCheckpointSaver,
    SynapseGraph,
    SynapseState,
    ToolRegistry,
)


def run(coro):
    return asyncio.run(coro)


# Mock LLM 输出脚本（按轮次索引，进度存在 scratchpad 中随 checkpoint 持久化）
SCRIPT = [
    # round 0：思考 + 坏 JSON（缺右括号）-> 触发 JSON 语法修复
    "<thought>需要查询天气，先尝试调用工具。</thought>\n"
    '{"action": "get_weather", "args": {"city": "深圳"',
    # round 1：JSON 合法但参数类型错误（city 应为 str）-> 触发参数校验修复
    "<thought>修正 JSON 格式。</thought>\n"
    '{"action": "get_weather", "args": {"city": 123}}',
    # round 2：正确调用
    "<thought>参数类型修正，重新调用。</thought>\n"
    '{"action": "get_weather", "args": {"city": "深圳"}}',
    # round 3：最终回答（无工具调用）
    "<thought>已拿到数据，组织最终回答。</thought>\n"
    "深圳 26°C 多云。",
]


class ScriptedLLM(BaseLLMAdapter):
    """按轮次输出脚本；round 由调用方从 scratchpad 显式传入，可随 checkpoint 续跑。"""

    model = "scripted"

    def __init__(self, script):
        self._script = script

    async def chat(self, messages, **kwargs):
        r = kwargs.get("round", 0)
        text = self._script[r] if 0 <= r < len(self._script) else "（脚本用尽）"
        return LLMResult(content=text, model=self.model)


def build_app(pause_at_fixer: bool = False):
    """组装被测图：registry / router / CoT / fixer / saver 全部显式注入。"""
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str, unit: str = "celsius") -> dict:
        """获取指定城市天气。

        Args:
            city: 城市名称。
            unit: 温度单位。
        """
        return {"city": city, "temp_c": 26, "condition": "多云", "unit": unit}

    router = LLMRouter()
    router.register("scripted", ScriptedLLM(SCRIPT), make_default=True)
    cot = CoTProcessor()
    fixer = JSONFixerNode(max_fixes=2)
    saver = MemoryCheckpointSaver()
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("llm_node")
    async def llm_node(state):
        r = state.scratchpad.get("llm_rounds", 0)
        result = await router.chat(state.messages, round=r)  # round 随 scratchpad 持久化
        state.scratchpad["llm_rounds"] = r + 1
        # CoT 隔离
        cleaned, thoughts = cot.extract(result.content)
        if thoughts:
            state.scratchpad.setdefault("thinking_logs", []).extend(thoughts)
        # 工具调用解析
        call = registry.parse_tool_call(cleaned)
        if call.error:
            state.scratchpad["parse_error"] = call.error
        elif call.name:
            state.scratchpad["current_tool_call"] = {"action": call.name, "args": call.args}
            state.messages.append({"role": "assistant", "content": cleaned})
        else:
            state.messages.append({"role": "assistant", "content": cleaned})
            state.scratchpad["done"] = True
        return state

    @app.router("llm_node")
    async def route_llm(state):
        if state.scratchpad.get("parse_error") or state.scratchpad.get("tool_error"):
            return "fixer_node"
        if state.scratchpad.get("current_tool_call"):
            return "tool_node"
        if state.scratchpad.get("done"):
            return "final_node"
        return "__END__"

    @app.node("tool_node")
    async def tool_node(state):
        call = state.scratchpad.pop("current_tool_call", None)
        if not call:
            return state
        res = await registry.acall(call["action"], **call.get("args", {}))
        if res.ok:
            state.scratchpad["tool_result"] = res.result
            state.messages.append(
                {"role": "tool", "name": res.name,
                 "content": json.dumps(res.result, ensure_ascii=False)}
            )
        else:
            state.scratchpad["tool_error"] = res.error  # 结构化错误交 fixer
        return state

    @app.router("tool_node")
    async def route_tool(state):
        return "fixer_node" if state.scratchpad.get("tool_error") else "llm_node"

    @app.node("fixer_node")
    async def fixer_node(state):
        await fixer(state)
        # 手动暂停点：坏 JSON 修复完成（首次进入 fixer）后暂停。
        # 暂停条件绑定 fix_attempts==1 快照 —— 恢复续跑后 attempts 已推进，暂停自然失效。
        if pause_at_fixer and state.scratchpad.get("fix_attempts") == 1 and not state.scratchpad.get("paused"):
            state.scratchpad["paused"] = True
        elif state.scratchpad.get("fix_attempts", 0) > 1:
            state.scratchpad.pop("paused", None)  # 暂停已过，清理标记
        return state

    @app.router("fixer_node")
    async def route_fixer(state):
        if state.scratchpad.get("paused") and state.scratchpad.get("fix_attempts") == 1:
            return "__END__"  # 暂停：提前结束 run，状态经 on_node_end 落盘
        return "llm_node" if state.error is None else "__END__"

    @app.node("final_node")
    async def final_node(state):
        state.final_output = state.messages[-1]["content"]
        return state

    app.set_entry_point("llm_node")

    @app.on_node_end
    async def checkpoint_hook(node, state):
        await saver.save(state.thread_id, state)  # 每节点结束落盘

    return app, saver


def make_state(thread_id):
    return SynapseState(
        thread_id=thread_id,
        messages=[{"role": "user", "content": "深圳天气怎么样？"}],
    )


def all_message_text(state) -> str:
    return "".join(str(m.get("content", "")) for m in state.messages)


# ============================================================================
# 检查点 1：CoT 隔离
# ============================================================================


def test_cot_thoughts_never_leak_into_messages():
    app, _ = build_app()
    final = run(app.run(make_state("t-cot")))

    # <thought> 只存在于 scratchpad，主 messages 零残留
    text = all_message_text(final)
    assert "<thought>" not in text
    assert "</thought>" not in text
    # 4 轮 LLM 输出的思考全部归档
    assert final.scratchpad["thinking_logs"] == [
        "需要查询天气，先尝试调用工具。",
        "修正 JSON 格式。",
        "参数类型修正，重新调用。",
        "已拿到数据，组织最终回答。",
    ]
    assert final.final_output == "深圳 26°C 多云。"
    assert final.step_count == 9  # llm,fix,llm,tool,fix,llm,tool,llm,final


# ============================================================================
# 检查点 2：Tool 校验 —— 非法参数被准确捕捉为结构化错误
# ============================================================================


def test_tool_registry_structured_validation_error():
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str) -> dict:
        """获取天气。Args:\n        city: 城市名。"""
        return {"city": city}

    # 非法参数：city=123（应为 str）-> 结构化错误含字段名 + 原因
    res = run(registry.acall("get_weather", city=123))
    assert not res.ok
    assert "字段[city]" in res.error
    assert "string" in res.error  # pydantic: Input should be a valid string

    # 合法参数正常通过
    ok = run(registry.acall("get_weather", city="深圳"))
    assert ok.ok and ok.result == {"city": "深圳"}

    # 缺必填参数同样结构化
    missing = run(registry.acall("get_weather"))
    assert not missing.ok and "字段[city]" in missing.error


def test_parse_tool_call_structured_json_error():
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str) -> dict:
        """天气。"""
        return {}

    # 坏 JSON（未闭合）-> JSONDecodeError 结构化信息
    call = registry.parse_tool_call('{"action": "get_weather", "args": {"city": "深圳"')
    assert not call.ok
    assert "JSONDecodeError" in call.error

    # 未知工具
    unknown = registry.parse_tool_call('{"action": "fly", "args": {}}')
    assert not unknown.ok and "未知工具" in unknown.error


def test_parse_tool_call_fixes_windows_path_escaping():
    """Windows 路径坑：LLM 输出 `D:\\dir`（单反斜杠）→ 非法转义 → 自动补全。"""
    registry = ToolRegistry()

    @registry.tool
    def read_file(path: str) -> dict:
        """读文件。Args:\n        path: 路径。"""
        return {}

    # 单反斜杠的非法 JSON（\" 会把字符串提前闭合）
    bad = r'{"action": "read_file", "args": {"path": "D:\AI\Agent\a.txt"}}'
    call = registry.parse_tool_call(bad)
    assert call.ok, call.error
    assert call.args["path"] == r"D:\AI\Agent\a.txt"

    # 合法 JSON 不受影响
    good = r'{"action": "read_file", "args": {"path": "D:\\AI\\Agent"}}'
    call2 = registry.parse_tool_call(good)
    assert call2.ok and call2.args["path"] == r"D:\AI\Agent"


# ============================================================================
# 检查点 3：Checkpoint —— 半途暂停 -> MemoryCheckpointSaver 读取 -> 无缝恢复
# ============================================================================


def test_checkpoint_pause_then_seamless_resume():
    app, saver = build_app(pause_at_fixer=True)

    # ---- 第一段：运行到 fixer 修复坏 JSON 后手动暂停 ----
    s1 = run(app.run(make_state("t-resume")))
    assert s1.scratchpad.get("paused") is True
    assert s1.scratchpad.get("fix_attempts") == 1  # 只修了坏 JSON
    assert s1.scratchpad.get("llm_rounds") == 1    # 只消费了 round 0
    assert s1.step_count == 2                      # llm, fixer

    # ---- 用 saver 按 thread_id 读取快照（不是原对象） ----
    restored = run(saver.load("t-resume"))
    assert restored is not None
    assert restored.thread_id == "t-resume"
    assert restored.step_count == 2
    assert restored.scratchpad["fix_attempts"] == 1
    assert "<thought>" not in all_message_text(restored)  # 暂停点 messages 同样干净

    # ---- 第二段：从 checkpoint 恢复，无缝续跑 ----
    final = run(app.run(restored))
    assert final.final_output == "深圳 26°C 多云。"
    assert final.scratchpad["fix_attempts"] == 2   # 补上参数校验修复
    assert final.scratchpad["llm_rounds"] == 4     # 4 轮全部消费，未重放
    assert len(final.scratchpad["thinking_logs"]) == 4
    assert final.step_count == 9                   # 2 + 7，步数连续累计


def test_resumed_run_equals_full_run():
    """恢复续跑与一次跑完的最终状态必须逐字段一致。"""
    app_full, _ = build_app(pause_at_fixer=False)
    app_pause, saver = build_app(pause_at_fixer=True)

    full = run(app_full.run(make_state("t-full")))

    s1 = run(app_pause.run(make_state("t-pause")))
    restored = run(saver.load("t-pause"))
    resumed = run(app_pause.run(restored))

    assert resumed.final_output == full.final_output
    assert resumed.step_count == full.step_count
    assert resumed.scratchpad == full.scratchpad
    assert resumed.messages == full.messages  # 消息流逐条一致（含修复 prompt 与工具结果）


def test_checkpoint_snapshot_isolation():
    """快照是深拷贝：外部修改原 state 不影响已保存的 checkpoint。"""
    app, saver = build_app()
    state = make_state("t-iso")
    state.scratchpad["llm_rounds"] = 5
    run(saver.save("t-iso", state))
    state.scratchpad["llm_rounds"] = 999  # 外部改动

    restored = run(saver.load("t-iso"))
    assert restored.scratchpad["llm_rounds"] == 5
