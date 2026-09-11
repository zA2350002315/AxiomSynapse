"""AxiomSynapse 完整闭环 Demo（独立运行）：定义工具 → 组装节点 → 挂载 Saver → 运行。"""
from __future__ import annotations
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


import asyncio
import json
from typing import Any, Dict, List, Sequence

from synapse_agent import (
    BaseLLMAdapter,
    CoTProcessor,
    ContextCompressor,
    DeepSeekAdapter,
    GraphTracer,
    HumanApprovalNode,
    JSONFixerNode,
    LLMRouter,
    LLMResult,
    MemoryCheckpointSaver,
    SQLiteCheckpointSaver,
    SynapseError,
    SynapseGraph,
    SynapseState,
    ToolRegistry,
)

#     DEMO 中的 llm 换成 live_llm 即可（同一 LLMRouter 规范接入）。

class ScriptedLLM(BaseLLMAdapter):
    """离线确定性 LLM：按调用次数依次返回脚本内容（用于 Demo / 测试）。"""

    model = "scripted-demo"

    def __init__(self, script: Sequence[str]) -> None:
        self._script = list(script)

    async def chat(self, messages: List[Dict[str, Any]], **kwargs: Any) -> LLMResult:
        text = self._script.pop(0) if self._script else "（脚本已用尽）抱歉，没有更多内容。"
        # 模拟真实 token 计量（真实 DeepSeek 会在 usage 中返回）
        return LLMResult(
            content=text, model=self.model,
            usage={"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119},
        )

async def main() -> None:
    print("=" * 64)
    print("AxiomSynapse 生产级闭环 Demo")
    print("=" * 64)

    # ---- 1. 工具注册（业务层，显式注入） ----
    registry = ToolRegistry(name="demo-tools")

    @registry.tool
    def get_weather(city: str, unit: str = "celsius") -> dict:
        """获取指定城市的当前天气。

        Args:
            city: 城市名称，如"深圳"。
            unit: 温度单位，celsius 或 fahrenheit，默认 celsius。
        """
        return {"city": city, "temp_c": 26, "condition": "多云", "unit": unit}

    print("\n[1] 工具 Schema 自动提取")
    for spec in registry.list_tools():
        print(f"    - {spec.name}: {spec.description}")
        print(f"      schema = {json.dumps(spec.parameters, ensure_ascii=False)}")

    # ---- 2. LLM 适配（统一多模型路由：scripted 确定性 + DeepSeek 规范接入） ----
    router = LLMRouter()
    # 2a. 离线确定性 LLM（本 Demo 运行用）
    script = [
        # 第 1 次：JSON 语法错误（缺右括号）-> 触发 JSONFixer 的 parse 修复
        "<thought>用户想知道深圳天气，我需要调用天气工具。</thought>\n"
        '{"action": "get_weather", "args": {"city": "深圳"',
        # 第 2 次：JSON 合法但参数类型错误（city 应为 str）-> 触发参数校验修复
        '{"action": "get_weather", "args": {"city": 123}}',
        # 第 3 次：正确调用
        '<thought>修正参数类型，重新调用。</thought>\n'
        '{"action": "get_weather", "args": {"city": "深圳"}}',
        # 第 4 次：最终回答（无工具调用）
        "<thought>已获取天气数据，组织最终回答。</thought>\n"
        "深圳今天 26°C，多云，适合出行。",
    ]
    router.register("scripted-demo", ScriptedLLM(script), make_default=True)

    # 2b. 真实 DeepSeek 规范接入（生产环境请用环境变量注入 key，勿硬编码）
    deepseek_key = __import__("os").environ.get("DEEPSEEK_API_KEY")
    if deepseek_key:
        router.register(
            "deepseek-v4-flash",
            DeepSeekAdapter(
                api_key=deepseek_key,
                model="deepseek-v4-flash",
                base_url="https://api.deepseek.com/v1",
            ),
        )
    else:
        print("\n[2] 警告：未设置 DEEPSEEK_API_KEY，跳过 DeepSeek 模型注册（仅使用 scripted-demo）")
    print("\n[2] 多模型路由就绪:", router.available_models())

    # ---- 3. 功能节点注入（CoT 隔离 + JSONFixer） ----
    cot = CoTProcessor()
    fixer = JSONFixerNode(max_fixes=2)

    # ---- 4. 组装图节点（依赖全部显式注入闭包，无隐式全局变量） ----
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("llm_node", max_retries=1)
    async def llm_node(state: SynapseState) -> SynapseState:
        # 新一轮 LLM 生成开始：清除上一轮的解析/工具错误标记
        # （JSONFixerNode 已把错误归档到 scratchpad['last_error']）
        state.scratchpad.pop("parse_error", None)
        state.scratchpad.pop("tool_error", None)
        result = await router.chat(state.messages)  # 注入的 LLMRouter
        # 供 GraphTracer 做实时 Token 统计（tracer 消费后移除）
        if result.usage:
            state.scratchpad["last_usage"] = result.usage
        # 思考流隔离：<thought> 写入 scratchpad['thinking_logs']
        cleaned, thoughts = cot.extract(result.content)
        if thoughts:
            state.scratchpad.setdefault("thinking_logs", []).extend(thoughts)
        # 解析工具调用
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
    async def route_after_llm(state: SynapseState) -> str:
        if state.scratchpad.get("parse_error") or state.scratchpad.get("tool_error"):
            return "fixer_node"
        if state.scratchpad.get("current_tool_call"):
            return "tool_node"
        if state.scratchpad.get("done"):
            return "final_node"
        return "__END__"

    @app.node("tool_node")
    async def tool_node(state: SynapseState) -> SynapseState:
        call = state.scratchpad.pop("current_tool_call", None)
        if not call:
            return state
        result = await registry.acall(call["action"], **call.get("args", {}))
        # 供 GraphTracer 做工具参数快照（tracer 消费后移除）
        state.scratchpad["last_tool_call"] = {
            "name": result.name, "args": call.get("args", {}),
            "ok": result.ok,
            "result": result.result if result.ok else None,
            "error": result.error if not result.ok else None,
        }
        if result.ok:
            state.scratchpad["tool_result"] = result.result
            state.messages.append({
                "role": "tool", "name": result.name,
                "content": json.dumps(result.result, ensure_ascii=False),
            })
        else:
            state.scratchpad["tool_error"] = result.error  # 交给 fixer
        return state

    @app.router("tool_node")
    async def route_after_tool(state: SynapseState) -> str:
        if state.scratchpad.get("tool_error"):
            return "fixer_node"  # 工具失败（参数校验/执行异常）也交给 fixer 纠错
        return "llm_node"  # 成功则把工具结果交回 LLM 生成最终回答

    @app.node("fixer_node")
    async def fixer_node(state: SynapseState) -> SynapseState:
        return await fixer(state)  # 注入的 JSONFixerNode

    @app.router("fixer_node")
    async def route_after_fixer(state: SynapseState) -> str:
        return "llm_node" if state.error is None else "__END__"

    @app.node("final_node")
    async def final_node(state: SynapseState) -> SynapseState:
        state.final_output = state.messages[-1]["content"]
        return state

    app.set_entry_point("llm_node")

    # ---- 5. 挂载可观测性（色彩日志 + JSON Trace）+ Checkpoint Saver ----
    saver = MemoryCheckpointSaver()
    tracer = GraphTracer(trace_file="synapse_trace.jsonl").attach(app)

    @app.on_node_end
    async def checkpoint_hook(node: str, state: SynapseState) -> None:
        await saver.save(state.thread_id, state)  # 每步落盘

    # ---- 6. 运行闭环 ----
    print("\n[3] 运行闭环...")
    state = SynapseState(
        thread_id="demo-001",
        messages=[{"role": "user", "content": "深圳今天天气怎么样？"}],
    )
    final = await app.run(state)

    print("\n[4] 运行日志")
    print(f"    总步数        : {final.step_count}")
    print(f"    思考流        : {final.scratchpad.get('thinking_logs')}")
    print(f"    修复次数      : {final.scratchpad.get('fix_attempts', 0)}")
    print(f"    工具结果      : {final.scratchpad.get('tool_result')}")
    print(f"    最终回答      : {final.final_output}")
    print(f"    Trace 事件    : {len(tracer.events())} 条 → synapse_trace.jsonl")

    # ---- 7. Checkpoint 恢复验证 ----
    print("\n[5] Checkpoint 恢复验证")
    restored = await saver.load("demo-001")
    print(f"    恢复 thread   : {restored.thread_id}")
    print(f"    恢复 step     : {restored.step_count}")
    print(f"    恢复 final    : {restored.final_output}")
    print(f"    消息数        : {len(restored.messages)}")
    assert restored.final_output == final.final_output
    print("\nDemo 闭环验证通过 ✅")



if __name__ == "__main__":
    asyncio.run(main())
