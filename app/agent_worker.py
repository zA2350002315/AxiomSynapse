"""AgentWorker —— 子 Agent 封装：独立 SynapseGraph + 工具子集 + 独立会话状态。

通过官方 mcp SDK（FastMCP, stdio 传输）把子 Agent 暴露为 MCP server：
主引擎用现有 MCPToolAdapter 客户端直接调用，模型通过 `delegate` 工具
把子任务转交给子 Agent，实现多 Agent 协作（子 Agent 返回结构化 handoff）。

用法::

    worker = AgentWorker(name="研究员", system_prompt="...", tools=[http_get, ...])
    create_worker_server(worker).run(transport="stdio")

或命令行::

    python agent_worker.py --name 研究员 --system-prompt "..." --model deepseek-v4-flash
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# 以脚本方式启动（python app/agent_worker.py）时，sys.path[0] 是 app/ 目录而非项目根，
# 导致 `import synapse_agent` 失败（ModuleNotFoundError）。主进程用 `python -m app.server`
# 启动时项目根在 sys.path 里，但子进程不会继承这个差异；
# 显式把项目根插入搜索路径，兼容「脚本启动」与「-m 启动」两种方式。
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.fastmcp import FastMCP

from synapse_agent import (
    CoTProcessor,
    LLMRouter,
    MemoryCheckpointSaver,
    SynapseGraph,
    SynapseState,
    ToolRegistry,
)
from synapse_agent.llm import _REASONING_FALLBACK  # 工具轮 reasoning 回传占位（与 llm.normalize_input 同源）

# 默认模型唯一来源（models.json）——与主引擎一致，不硬编码任何内置模型名
from app.models_config import configured_default_model

# 与主引擎共用同一套多模型路由注册（按 env 凭据 + model 名自动选适配器）
from app.llm_registry import build_router_from_env
# .env 是凭据的权威来源；os.environ 仅作补充（父进程 server 可能已注入）
from app.mcp_servers import load_env

# 子 Agent 默认工具（复用主引擎内建函数对象，零重复实现）
from app.agent_engine import (
    db_execute,
    db_query,
    http_get,
    http_post,
    find_skill,
    list_skills,
    load_skill,
    read_skill_file,
    run_skill_script,
)
from app.builtin_tools import extract_image_urls  # 生图结果链接收集
from app.mcp_adapter import MCPToolAdapter  # 接入生图 MCP server（与主代理共用生图能力）
from app.tool_args import parse_tool_args

# 按名称取工具函数（CLI --tools "http_get,db_query" 用）
_BUILTIN_TOOLS: Dict[str, Callable] = {
    "http_get": http_get,
    "http_post": http_post,
    "db_query": db_query,
    "db_execute": db_execute,
    # 技能系统（SKILL.md 库）：子 Agent 可按需启用 find_skill/load_skill/list_skills
    "find_skill": find_skill,
    "load_skill": load_skill,
    "list_skills": list_skills,
    "read_skill_file": read_skill_file,
    "run_skill_script": run_skill_script,
}


class AgentWorker:
    """子 Agent：独立图实例 + 工具子集 + 独立会话。run(task) 返回结构化 handoff。"""

    def __init__(
        self,
        name: str,
        system_prompt: str,
        *,
        tool_id: str = "",
        tools: Optional[List[Callable]] = None,
        api_key: Optional[str] = None,
        base_url: str = "https://api.deepseek.com/v1",
        # 不硬编码默认模型：None = 未指定，回落到 models.json 的 default_model
        model: Optional[str] = None,
        max_steps: int = 12,
    ) -> None:
        self.name = name
        # MCP 工具名须为 ASCII：工具名前缀用 tool_id（如 researcher/coder），name 仅作展示
        self.tool_id = tool_id or name
        self.system_prompt = system_prompt
        # 未指定模型时取配置默认（workers.json 里 model 为空串的子 Agent 走这里）
        self.model = model or configured_default_model() or None
        self.max_steps = max_steps
        # 独立工具注册表（子 Agent 只能用它自己的工具子集）
        self.registry = ToolRegistry(name=f"worker-{name}")
        # 子 Agent 默认只给只读工具（http_get/db_query）：写/副作用操作留在主 Agent 层，
        # 走主引擎的 HITL 审批后再执行 —— 审批边界不因委派而绕过。
        # 自定义工具集：tools 可传函数或工具名字符串（见 _BUILTIN_TOOLS）。
        fns: List[Callable] = []
        for t in (tools or [http_get, db_query]):
            if isinstance(t, str):
                if t == "image_gen":
                    # 生图工具由独立的生图 MCP server 提供（主/子代理共用同一套生图能力）。
                    # 连接是异步且需事件循环，放 run() 里懒加载（见 _ensure_image_mcp）。
                    self._needs_image_mcp = True
                elif t not in _BUILTIN_TOOLS:
                    raise ValueError(f"未知子 Agent 工具 '{t}'（可选: {sorted(_BUILTIN_TOOLS)}）")
                else:
                    fns.append(_BUILTIN_TOOLS[t])
            else:
                fns.append(t)
        for fn in fns:
            self.registry.register(fn)
        self._image_adapter: Optional[MCPToolAdapter] = None
        self._image_lock = asyncio.Lock()
        # 独立 LLM 路由 + 独立 checkpoint（进程内隔离）。
        # 复用主引擎同一套 build_router_from_env：按 env 凭据 + model 名自动选适配器，
        # 从而实现「不同子 Agent 用不同模型」——model 由 workers.json / --model 指定。
        self.router = LLMRouter(default_model=model)
        # 凭据来源：.env 权威，os.environ 补充；CLI --api-key / --base-url 可覆盖
        env = {**os.environ, **load_env()}
        if api_key:
            env["DEEPSEEK_API_KEY"] = api_key
        if base_url and base_url != "https://api.deepseek.com/v1":
            env["DEEPSEEK_BASE_URL"] = base_url
        build_router_from_env(self.router, env, model)
        self.saver = MemoryCheckpointSaver()
        self.cot = CoTProcessor()
        self.app = self._build_graph()

    def _build_tools(self) -> List[Dict[str, Any]]:
        return [
            {"type": "function", "function": {
                "name": s.name, "description": s.description, "parameters": s.parameters,
            }}
            for s in self.registry.list_tools()
        ]

    def _build_graph(self) -> SynapseGraph:
        app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=self.saver)

        @app.node("llm_node", max_retries=1)
        async def llm_node(state: SynapseState) -> SynapseState:
            state.scratchpad.pop("tool_call", None)
            system_msg = {"role": "system", "content": self.system_prompt}
            result = await self.router.chat(
                [system_msg, *state.messages], model=self.model, tools=self._build_tools()
            )
            if result.usage:
                state.scratchpad["last_usage"] = result.usage
                # 可视化：详情抽屉「输入预览」（最近 user/tool 消息，有界截断）
                _msgs = [system_msg, *state.messages]
                _recent = [m for m in _msgs if m.get("role") in ("user", "tool")][-2:]
                state.scratchpad["last_input"] = "\n".join(
                    f"[{m.get('role', '?')}] {str(m.get('content', ''))[:400]}" for m in _recent
                ) or "(无上下文)"
            cleaned, thoughts = self.cot.extract(result.content)
            # 推理模型的 reasoning_content（独立思考通道）优先于 content 内嵌 <thought>
            if result.reasoning:
                thoughts = [result.reasoning] + thoughts
            if thoughts:
                state.scratchpad.setdefault("thinking_logs", []).extend(thoughts)
            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": cleaned}
            if result.reasoning:
                assistant_msg["reasoning_content"] = result.reasoning
            if result.tool_calls:
                # 工具调用轮：reasoning_content 必须带（thinking 模式后续请求回传义务，
                # 缺失会导致 DeepSeek 等 400）。优先模型 reasoning，回退 CoT，再补占位。
                if not assistant_msg.get("reasoning_content"):
                    assistant_msg["reasoning_content"] = (
                        "".join(thoughts) if thoughts else _REASONING_FALLBACK
                    )
                tc = result.tool_calls[0]
                fn = tc["function"]
                # 防御式解析：模型 arguments 可能截断/非法，失败回退空参数 + 告警，
                # 保留调用让工具执行报错、模型下一轮自愈
                _args, _warn = parse_tool_args(fn["arguments"], fn["name"])
                if _warn:
                    state.scratchpad.setdefault("_engine_warns", []).append(_warn)
                state.scratchpad["tool_call"] = {
                    "action": fn["name"],
                    "args": _args,
                    "id": tc["id"],
                }
                assistant_msg["tool_calls"] = [tc]
                # 可视化：详情抽屉「LLM 决策输出」（回复摘要 + 调用的工具）
                _out = []
                if cleaned:
                    _out.append(cleaned[:700])
                _out.append("🔧 调用: " + fn["name"])
                state.scratchpad["last_output"] = "\n".join(_out)
            else:
                state.scratchpad["done"] = True
                state.scratchpad["last_output"] = (cleaned[:700] if cleaned else "(空响应)") + "\n（决策：直接收尾，不调用工具）"
            state.messages.append(assistant_msg)
            return state

        @app.router("llm_node")
        async def route_llm(state: SynapseState) -> str:
            call = state.scratchpad.get("tool_call")
            if call:
                return "tool_node"
            return "final_node" if state.scratchpad.get("done") else "__END__"

        @app.node("tool_node")
        async def tool_node(state: SynapseState) -> SynapseState:
            call = state.scratchpad.pop("tool_call", None)
            if not call:
                return state
            args = dict(call.get("args", {}))
            result = await self.registry.acall(call["action"], **args)
            if result.ok:
                state.scratchpad.setdefault("generated_images", []).extend(
                    extract_image_urls(str(result.result)))
            state.scratchpad["last_tool_call"] = {
                "name": result.name, "args": args, "ok": result.ok,
                "error": result.error if not result.ok else None,
            }
            text = str(result.result) if result.ok else f"[工具 {result.name} 报错] {result.error}"
            if len(text) > 4000:
                text = text[:4000] + "…"
            state.scratchpad.setdefault("tools_used", []).append(result.name)
            state.messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": text,
            })
            return state

        @app.router("tool_node")
        async def route_tool(state: SynapseState) -> str:
            return "llm_node"  # 工具结果交回 LLM 总结（子 Agent 第二步出最终结论）

        @app.node("final_node")
        async def final_node(state: SynapseState) -> SynapseState:
            state.final_output = state.messages[-1].get("content", "")
            return state

        app.set_entry_point("llm_node")
        return app

    async def _ensure_image_mcp(self) -> None:
        """懒加载生图 MCP server（进程内只连一次，带锁防并发重复注册）。

        把生图 MCP 的 image_gen 等工具注册进本子 Agent 的 registry，
        使子 Agent 与主代理共用同一套生图能力（配置在 image_config.json）。
        """
        if not getattr(self, "_needs_image_mcp", False) or self._image_adapter is not None:
            return
        async with self._image_lock:
            if self._image_adapter is not None:
                return
            image_server = Path(__file__).resolve().parent / "mcp_image_server.py"
            adapter = MCPToolAdapter(
                [sys.executable, str(image_server)],
                name="imagegen",
                timeout=200.0,  # 出图常需 30-60s，调大避免默认 30s read 超时
                # 继承父进程（主 server）已注入的 env，含 OPENROUTER_API_KEY 等
                # 白名单透传：Windows CreateProcess 拒收 > 32767 字符的全量 env。
                # 仅带生图 MCP 真正需要的凭据（来自 .env 权威 + os.environ 补充），
                # 避免父进程里超长 env 变量（如 ACC_PRODUCT_CONFIG_V3）致子进程启动 ValueError。
                env={**load_env(), **{k: v for k, v in os.environ.items()
                                       if k.endswith("_API_KEY") or k.endswith("_BASE_URL")
                                       or k in ("PATH", "SYSTEMROOT", "TEMP", "TMP",
                                                "PYTHONIOENCODING", "LANG", "LC_ALL")}},
            )
            try:
                await adapter.initialize()
                adapter.register_to_synapse(self.registry)
                self._image_adapter = adapter
            except Exception as exc:  # noqa: BLE001 - 生图 MCP 不可用不应阻断子 Agent 其它能力
                print(f"[worker {self.name}] 生图 MCP 连接失败，跳过 image_gen: {exc}", flush=True)

    async def run(self, task: str) -> Dict[str, Any]:
        """执行子任务，返回结构化 handoff（summary/evidence/confidence/...）。"""
        await self._ensure_image_mcp()  # 首次运行按需接入生图 MCP
        t0 = time.monotonic()
        thread_id = f"{self.name}-{uuid.uuid4().hex[:8]}"
        state = SynapseState(thread_id=thread_id, messages=[])
        state.messages.append({"role": "user", "content": task})
        try:
            final = await self.app.run(state)
            reply = final.final_output or ""
            usage = state.scratchpad.get("last_usage") or {}
            tokens = (usage.get("total_tokens") or
                      (usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)) or 0)
            return {
                "ok": True,
                "worker": self.name,
                "summary": reply,
                "evidence": state.scratchpad.get("tools_used", []),
                "images": list(dict.fromkeys(state.scratchpad.get("generated_images", []))),
                "confidence": 0.9 if reply else 0.0,
                "open_questions": [],
                "tool_state": {"tools_used": state.scratchpad.get("tools_used", [])},
                "step_count": final.step_count,
                "duration_ms": round((time.monotonic() - t0) * 1000, 1),
                "tokens": tokens,
            }
        except Exception as exc:  # noqa: BLE001 - 子 Agent 失败也要结构化回传
            return {
                "ok": False,
                "worker": self.name,
                "summary": "",
                "evidence": [],
                "confidence": 0.0,
                "open_questions": [],
                "tool_state": {},
                "step_count": 0,
                "duration_ms": round((time.monotonic() - t0) * 1000, 1),
                "tokens": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }


def create_worker_server(worker: AgentWorker) -> FastMCP:
    """把 AgentWorker 包装成 FastMCP server（stdio 传输）。

    工具名带 worker 标识前缀（``delegate_<name>``），多角色子 Agent 共存时
    在 ToolRegistry 中不会重名冲突。
    """
    mcp = FastMCP(worker.name)
    tname = f"delegate_{worker.tool_id}"

    @mcp.tool(name=tname)
    async def delegate(task: str) -> str:
        """把子任务交给该子 Agent 执行。task: 明确的子任务指令（含目标与约束）。
        返回结构化 JSON：{ok, summary, evidence, confidence, open_questions, step_count, duration_ms, tokens}。"""
        result = await worker.run(task)
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool(name=f"{tname}_many")
    async def delegate_many(tasks: List[str]) -> str:
        """并行委派多个独立子任务给该子 Agent（内部并发执行，互不干扰）。
        返回 JSON 数组，每个元素是单个任务的结构化结果。"""
        results = await asyncio.gather(*(worker.run(t) for t in tasks))
        return json.dumps(list(results), ensure_ascii=False)

    return mcp


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="子 Agent MCP server（stdio）")
    ap.add_argument("--name", default="worker", help="子 Agent 展示名（可中文）")
    ap.add_argument("--id", default="", help="子 Agent 工具名前缀（ASCII，如 researcher）")
    ap.add_argument("--system-prompt", default="你是子 Agent，按要求完成任务，用简洁中文返回结论。")
    ap.add_argument("--tools", default="", help="工具名列表，逗号分隔（http_get,http_post,db_query,db_execute）")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--model", default=None, help="子 Agent 模型；缺省则用 models.json 的 default_model")
    ap.add_argument("--base-url", default="https://api.deepseek.com/v1")
    args = ap.parse_args()

    worker = AgentWorker(
        name=args.name,
        tool_id=args.id or args.name,
        system_prompt=args.system_prompt,
        tools=[t.strip() for t in args.tools.split(",") if t.strip()] if args.tools else None,
        api_key=args.api_key,
        model=args.model,
        base_url=args.base_url,
    )
    create_worker_server(worker).run(transport="stdio")


if __name__ == "__main__":
    main()
