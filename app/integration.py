"""app/integration.py — 新模块统一集成。

把 RAG / 多智能体 / 预构建工具集 / 可观测性接入到主流程。
所有集成默认启用，无需环境变量开关。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Dict, List, Optional
import logging

logger = logging.getLogger(__name__)


# ============================================================================
# 全局集成状态（供 API 接口访问）
# ============================================================================

_integration_state: Dict[str, Any] = {
    "rag_pipeline": None,
    "replay_manager": None,
    "tracer": None,
    "task_executor": None,
}


def get_integration_state() -> Dict[str, Any]:
    """获取集成全局状态。"""
    return _integration_state


# ============================================================================
# 可观测性集成
# ============================================================================

def init_observability(service_name: str = "axiom-synapse") -> Dict[str, Any]:
    """初始化可观测性模块（默认启用分布式追踪和会话回放）。

    可选环境变量（仅用于配置，不控制开关）：
    - SA_OTLP_ENDPOINT=http://localhost:4317 OpenTelemetry 端点
    - SA_JSON_LOGGING=1 启用 JSON 格式日志（默认关闭，避免影响现有日志）
    - SA_LOG_LEVEL=INFO 日志级别
    - SA_LOG_FILE=path 日志文件路径
    - SA_REPLAY_DIR=./data/replays 会话回放存储目录

    Args:
        service_name: 服务名称

    Returns:
        初始化的模块字典
    """
    result = {}

    # 分布式追踪（默认启用）
    try:
        from app.tracing import get_tracer
        otlp_endpoint = os.environ.get("SA_OTLP_ENDPOINT")
        tracer = get_tracer(
            service_name=service_name,
            otlp_endpoint=otlp_endpoint,
            enabled=True,
        )
        result["tracer"] = tracer
        _integration_state["tracer"] = tracer
        logger.info(f"[observability] 分布式追踪已启用" + (f"，OTLP 端点: {otlp_endpoint}" if otlp_endpoint else ""))
    except Exception as exc:
        logger.info(f"[observability] 分布式追踪初始化失败（不影响主流程）: {exc}")

    # 结构化日志（可选，默认关闭）
    if os.environ.get("SA_JSON_LOGGING") == "1":
        try:
            from app.structured_logging import setup_logging
            log_level = os.environ.get("SA_LOG_LEVEL", "INFO")
            log_file = os.environ.get("SA_LOG_FILE")
            setup_logging(
                level=log_level,
                json_format=True,
                service_name=service_name,
                log_file=log_file,
            )
            result["json_logging"] = True
            logger.info(f"[observability] JSON 格式日志已启用，级别: {log_level}")
        except Exception as exc:
            logger.info(f"[observability] JSON 日志初始化失败: {exc}")

    # 会话回放（默认启用）
    try:
        from app.session_replay import get_replay_manager
        replay_dir = os.environ.get("SA_REPLAY_DIR", "./data/replays")
        replay_manager = get_replay_manager(storage_dir=replay_dir)
        result["replay_manager"] = replay_manager
        _integration_state["replay_manager"] = replay_manager
        logger.info(f"[observability] 会话回放已启用，存储目录: {replay_dir}")
    except Exception as exc:
        logger.info(f"[observability] 会话回放初始化失败（不影响主流程）: {exc}")

    return result


def record_chat_request(
    replay_manager: Optional[Any],
    thread_id: str,
    user_input: str,
    assistant_output: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    """记录对话请求到会话回放。

    Args:
        replay_manager: 会话回放管理器
        thread_id: 会话 ID
        user_input: 用户输入
        assistant_output: 助手输出
        error: 错误信息
    """
    if replay_manager is None:
        return

    try:
        replay_manager.start_turn(thread_id, user_input)
        replay_manager.end_turn(thread_id, assistant_output=assistant_output, error=error)
    except Exception as exc:
        logger.info(f"[observability] 会话回放记录失败: {exc}")

# ============================================================================
# 预构建工具集集成
# ============================================================================

def register_extra_tools(registry: Any) -> List[str]:
    """注册预构建工具集（默认启用全部工具组）。

    可选环境变量（仅用于配置，不控制开关）：
    - SA_EXTRA_TOOLS=web,database,file,git,api 指定启用的工具组（默认全部启用）

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    # 默认启用全部工具组
    all_groups = ["web", "database", "file", "git", "api"]
    enabled_tools = os.environ.get("SA_EXTRA_TOOLS", "")
    if enabled_tools:
        enabled_groups = [g.strip() for g in enabled_tools.split(",") if g.strip()]
    else:
        enabled_groups = all_groups

    if not enabled_groups:
        return []

    try:
        from app.tools_extra import register_all_extra_tools
        results = register_all_extra_tools(registry, enable=enabled_groups)
        total = sum(len(v) for v in results.values())
        logger.info(f"[tools_extra] 已注册 {total} 个额外工具: {list(results.keys())}")
        return [t for tools in results.values() for t in tools]
    except Exception as exc:
        logger.info(f"[tools_extra] 注册失败: {exc}")
        return []


# ============================================================================
# RAG 集成
# ============================================================================

def register_rag_tools(registry: Any) -> List[str]:
    """注册 RAG 工具（默认启用）。

    可选环境变量（仅用于配置，不控制开关）：
    - SA_RAG_STORE=memory|chroma|qdrant 向量存储后端（默认 memory）
    - SA_RAG_TOP_K=5 检索结果数

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    try:
        from app.rag import create_rag_pipeline

        # 创建 RAG 流水线
        store_type = os.environ.get("SA_RAG_STORE", "memory")
        top_k = int(os.environ.get("SA_RAG_TOP_K", "5"))

        pipeline = create_rag_pipeline(
            vector_store=store_type,
            top_k=top_k,
        )
        _integration_state["rag_pipeline"] = pipeline

        # 注册 rag_search 工具
        def rag_search(query: str, top_k: int = top_k) -> str:
            """检索知识库，返回相关文档片段。"""
            try:
                results = pipeline.search(query, top_k=top_k)
                if not results.records:
                    return "未找到相关文档"
                parts = []
                for i, doc in enumerate(results.records, 1):
                    score = doc.score
                    content = doc.text[:500]
                    parts.append(f"[{i}] (相似度: {score:.3f})\n{content}")
                return "\n\n".join(parts)
            except Exception as exc:
                return f"检索失败: {exc}"

        # 注册 rag_add_document 工具
        def rag_add_document(content: str, metadata: Optional[Dict[str, Any]] = None) -> str:
            """添加文档到知识库。"""
            try:
                chunk_count = pipeline.add_documents([content], metadata=[metadata or {}])
                return f"文档已添加，分块数: {chunk_count}"
            except Exception as exc:
                return f"添加失败: {exc}"

        registry.register(
            rag_search,
            name="rag_search",
            description="检索知识库，返回相关文档片段。适用于需要从文档库中查找信息的场景。",
            schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索查询"},
                    "top_k": {"type": "integer", "description": "返回结果数量", "default": top_k},
                },
                "required": ["query"],
            },
        )

        registry.register(
            rag_add_document,
            name="rag_add_document",
            description="添加文档到知识库，供后续检索使用。",
            schema={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "文档内容"},
                    "metadata": {"type": "object", "description": "文档元数据"},
                },
                "required": ["content"],
            },
        )

        logger.info(f"[rag] RAG 工具已启用，存储后端: {store_type}")
        return ["rag_search", "rag_add_document"]

    except Exception as exc:
        logger.info(f"[rag] RAG 工具注册失败: {exc}")
        return []


# ============================================================================
# 多智能体编排集成
# ============================================================================

def register_orchestration_tools(registry: Any, agent_getter: Optional[Any] = None) -> List[str]:
    """注册多智能体编排工具（默认启用）。

    Args:
        registry: 工具注册表
        agent_getter: 可选的回调函数，调用时返回全局 agent 实例（延迟绑定，启动时 agent 可能未创建）

    Returns:
        注册的工具名称列表
    """
    try:
        from app.orchestration import create_role_agent, create_orchestrator

        async def orchestrate_task(
            task: str,
            mode: str = "sequential",
            roles: Optional[List[str]] = None,
        ) -> str:
            """使用多智能体编排模式处理任务。

            Args:
                task: 任务描述
                mode: 编排模式（sequential/parallel/debate/vote/hierarchical）
                roles: 角色列表（researcher/coder/critic/writer/planner）
            """
            try:
                if roles is None:
                    roles = ["researcher", "coder", "critic"]

                # 延迟获取 agent 实例（启动时可能还没创建，工具调用时才需要）
                agent = None
                if agent_getter is not None:
                    try:
                        agent = agent_getter()
                    except Exception:
                        agent = None
                if agent is None:
                    return "编排失败：agent 实例未就绪，请先初始化 agent 后再调用编排工具"

                # 为每个角色创建独立的 agent 实例（clone_agent=True），共享核心资源但隔离状态
                agents = [create_role_agent(role, agent=agent, clone_agent=True) for role in roles]
                orchestrator = create_orchestrator(mode, agents)

                import uuid
                result = await orchestrator.run(task, thread_id="orch_" + uuid.uuid4().hex)

                parts = [f"编排模式: {mode}", f"参与角色: {', '.join(roles)}"]
                if result.final_answer:
                    parts.append(f"\n最终结果:\n{result.final_answer[:2000]}")
                if result.errors:
                    parts.append(f"\n错误: {result.errors}")
                return "\n".join(parts)

            except Exception as exc:
                return f"编排失败: {exc}"

        registry.register(
            orchestrate_task,
            name="orchestrate",
            description="使用多智能体编排模式处理复杂任务。支持顺序、并行、辩论、投票、层级等编排模式。",
            schema={
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "任务描述"},
                    "mode": {
                        "type": "string",
                        "description": "编排模式",
                        "enum": ["sequential", "parallel", "debate", "vote", "hierarchical"],
                        "default": "sequential",
                    },
                    "roles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "角色列表（researcher/coder/critic/writer/planner）",
                    },
                },
                "required": ["task"],
            },
        )

        logger.info("[orchestration] 多智能体编排工具已启用")
        return ["orchestrate"]

    except Exception as exc:
        logger.info(f"[orchestration] 编排工具注册失败: {exc}")
        return []


# ============================================================================
# 统一初始化入口
# ============================================================================

def init_durable_execution(agent_getter: Optional[Any] = None) -> Dict[str, Any]:
    """初始化 Durable Execution（持久化执行）模块。

    设置任务执行处理器，将任务输入转发给 agent 执行。
    启动时自动恢复未完成的任务。

    Args:
        agent_getter: 可选的回调函数，调用时返回全局 agent 实例

    Returns:
        初始化结果字典
    """
    from app.durable_execution import get_task_executor, get_task_manager

    executor = get_task_executor(max_concurrent=4)
    tm = get_task_manager()

    # 设置执行处理器：将任务输入转发给 agent 执行
    async def exec_handler(task, checkpoint):
        if agent_getter is None:
            return {"reply": "agent 未配置", "error": "no_agent"}
        agent = agent_getter()
        if agent is None:
            return {"reply": "agent 未就绪", "error": "agent_not_ready"}

        task_input = task.input or {}
        query = task_input.get("query", task_input.get("message", ""))
        thread_id = task.thread_id or task.task_id

        from synapse_agent import SynapseState
        from synapse_agent.core import checkpoint_observer
        from app.security.context import execution_role, execution_owner
        from app.state_schema import sp
        from app.bootstrap import await_engine
        from app.graph_runtime import build_graph

        async def drive():
            role = execution_role.set(task.metadata.get("auth_role", "restricted"))
            owner = execution_owner.set(task.metadata.get("owner_id", "local"))
            async def snapshot(graph, state, phase):
                if state.thread_id != thread_id:
                    return
                write = asyncio.create_task(asyncio.to_thread(
                    tm.save_checkpoint, task.task_id, thread_id=thread_id,
                    step=state.step_count, node_name=state.next_node or "",
                    state={"graph_state": state.model_dump(mode="json"),
                           "graph_spec": getattr(graph, "execution_spec", None)},
                    metadata={"phase": phase}))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await asyncio.gather(write, return_exceptions=True)
                    raise
            token = checkpoint_observer.set(snapshot)
            try:
                if checkpoint and "graph_state" in checkpoint.state:
                    if checkpoint.metadata.get("phase") == "before_node":
                        raise RuntimeError("节点执行结果不确定，已停止自动恢复以避免重复外部副作用；请核对后新建任务。")
                    state = SynapseState.model_validate(checkpoint.state["graph_state"])
                    sp.set(state, "_api_key_role", execution_role.get())
                    state.deadline_ts = None
                    spec = checkpoint.state.get("graph_spec")
                    graph = build_graph(agent, spec=spec, assign_global=False) if spec else agent.app
                    async with agent._lock_for(thread_id):
                        agent._run_model_ctx.set(task_input.get("model") or agent.model)
                        agent._thread_id_ctx.set(thread_id)
                        try:
                            if sp.get(state, "_interrupt"):
                                decision = task.metadata.get("approval_decision")
                                if decision:
                                    state = await graph.resume(state, decision=decision, note=task.metadata.get("approval_note"))
                            elif state.next_node:
                                state = await graph.run(state, resume_from=state.next_node)
                            result = agent._finalize(thread_id, state)
                            pid = sp.get(state, "_program_id")
                            if pid and not pid.startswith("loop:") and task.metadata.get("approval_decision") != "reject":
                                return await agent._verify_program_run(pid, thread_id, result)
                            return result
                        finally:
                            agent._run_cleanup()
                if checkpoint:
                    raise RuntimeError("旧检查点缺少图状态，无法安全恢复；请核对任务结果。")
                return await agent.run(thread_id, query, model=task_input.get("model"), mode=task_input.get("mode", "code"))
            finally:
                checkpoint_observer.reset(token)
                execution_role.reset(role)
                execution_owner.reset(owner)
        return await await_engine(drive())

    executor.set_exec_handler(exec_handler)
    executor.set_resume_handler(exec_handler)  # 恢复时使用相同处理器

    # 保存到全局状态
    _integration_state["task_executor"] = executor

    return {
        "task_executor": executor,
        "task_manager": tm,
        "max_concurrent": 4,
    }


def init_all_integrations(registry: Any, service_name: str = "axiom-synapse", agent_getter: Optional[Any] = None) -> Dict[str, Any]:
    """初始化所有集成模块（默认全部启用）。

    Args:
        registry: 工具注册表
        service_name: 服务名称
        agent_getter: 可选的回调函数，调用时返回全局 agent 实例（延迟绑定）

    Returns:
        初始化结果字典
    """
    result = {
        "observability": init_observability(service_name),
        "durable_execution": init_durable_execution(agent_getter=agent_getter),
        "extra_tools": [],
        "rag_tools": [],
        "orchestration_tools": [],
    }

    # 注册工具（需要 registry 已就绪）
    if registry is not None:
        result["extra_tools"] = register_extra_tools(registry)
        result["rag_tools"] = register_rag_tools(registry)
        result["orchestration_tools"] = register_orchestration_tools(registry, agent_getter=agent_getter)

    return result
