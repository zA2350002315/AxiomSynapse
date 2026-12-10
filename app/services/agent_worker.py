"""AgentWorker —— 子 Agent 封装：独立 SynapseGraph + 工具子集 + 独立会话状态。

通过官方 mcp SDK（MCPServer, stdio 传输）把子 Agent 暴露为 MCP server：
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
from app.agent_engine import DEFAULT_SUBAGENT_MAX_STEPS

# 以脚本方式启动（python app/agent_worker.py）时，sys.path[0] 是 app/ 目录而非项目根，
# 导致 `import synapse_agent` 失败（ModuleNotFoundError）。主进程用 `python -m app.fastapi_server`
# 启动时项目根在 sys.path 里，但子进程不会继承这个差异；
# 显式把项目根插入搜索路径，兼容「脚本启动」与「-m 启动」两种方式。
from app.app_paths import WRITABLE_DIR as _ROOT
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.mcpserver import MCPServer

from synapse_agent import (
    CoTProcessor,
    LLMRouter,
    MemoryCheckpointSaver,
    SynapseState,
    ToolRegistry,
)
from synapse_agent.keys import LAST_USAGE_KEY
from app.graph_runtime.worker_graph import build_worker_graph

# 默认模型唯一来源（models.json）——与主引擎一致，不硬编码任何内置模型名
from app.models_config import configured_default_model
from app.state_schema import sp

# 与主引擎共用同一套多模型路由注册（按 env 凭据 + model 名自动选适配器）
from app.llm_registry import build_router_from_env
# .env 是凭据的权威来源；os.environ 仅作补充（父进程 server 可能已注入）
from app.mcp_servers import load_env

# 子 Agent 默认工具（复用主引擎内建函数对象，零重复实现）
from app.agent_engine import (
    find_skill,
    list_skills,
    load_skill,
    read_skill_file,
    run_skill_script,
)
from app.tools_builtin import (
    db_execute,
    db_query,
    http_get,
    http_post,
)
from app.mcp_adapter import MCPToolAdapter  # 接入生图 MCP server（与主代理共用生图能力）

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
        max_steps: int = DEFAULT_SUBAGENT_MAX_STEPS,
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
        # （"image_gen" 字符串不再受支持：生图统一为主代理内建工具，子代理不接生图）
        fns: List[Callable] = []
        for t in (tools or [http_get, db_query]):
            if isinstance(t, str):
                if t not in _BUILTIN_TOOLS:
                    raise ValueError(f"未知子 Agent 工具 '{t}'（可选: {sorted(_BUILTIN_TOOLS)}）")
                fns.append(_BUILTIN_TOOLS[t])
            else:
                fns.append(t)
        for fn in fns:
            self.registry.register(fn)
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
        self.app = build_worker_graph(self)

    def _build_tools(self) -> List[Dict[str, Any]]:
        return [
            {"type": "function", "function": {
                "name": s.name, "description": s.description, "parameters": s.parameters,
            }}
            for s in self.registry.list_tools()
        ]

    async def run(self, task: str) -> Dict[str, Any]:
        """执行子任务，返回结构化 handoff（summary/evidence/confidence/...）。
        （生图 MCP 懒加载已移除：生图统一为主代理内建 image_gen，子代理不再接生图）"""
        t0 = time.monotonic()
        thread_id = f"{self.name}-{uuid.uuid4().hex[:8]}"
        state = SynapseState(thread_id=thread_id, messages=[])
        state.messages.append({"role": "user", "content": task})
        try:
            final = await self.app.run(state)
            reply = final.final_output or ""
            usage = sp.get(state, LAST_USAGE_KEY) or {}
            tokens = (usage.get("total_tokens") or
                      (usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)) or 0)
            return {
                "ok": True,
                "worker": self.name,
                "summary": reply,
                "evidence": state.tools_used,
                "images": list(dict.fromkeys(state.generated_images)),
                "confidence": 0.9 if reply else 0.0,
                "open_questions": [],
                "tool_state": {"tools_used": state.tools_used},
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


def create_worker_server(worker: AgentWorker) -> MCPServer:
    """把 AgentWorker 包装成 MCP server（MCPServer，stdio 传输）。

    工具名带 worker 标识前缀（``delegate_<name>``），多角色子 Agent 共存时
    在 ToolRegistry 中不会重名冲突。
    """
    mcp = MCPServer(worker.name)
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
