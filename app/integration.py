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
    async def execute_agent(task, checkpoint, meter=None):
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
            from pathlib import Path
            from app.sandbox import _TASK_WORKDIR
            role = execution_role.set(task.metadata.get("auth_role", "restricted"))
            owner = execution_owner.set(task.metadata.get("owner_id", "local"))
            directory = task.metadata.get("workspace", {}).get("workdir")
            workdir_token = _TASK_WORKDIR.set(Path(directory) if directory else None)
            from app.durable_execution.runtime import task_runtime
            runtime_token = task_runtime.set(meter)
            async def snapshot(graph, state, phase):
                if state.thread_id != thread_id:
                    return
                pause_reason = None
                if meter:
                    meter.observe(state)
                    if phase == "before_node":
                        from app.durable_execution.steering import pending_intents
                        from app.durable_execution.workspace import TaskWorkspace
                        _, live = await asyncio.to_thread(TaskWorkspace(tm).get,task.task_id)
                        pause_reason = "intent_change" if pending_intents(live) else "user_pause" if live.get("pause_requested") else meter.claim("nodes")
                        if pause_reason:
                            sp.set(state,"_interrupt",{"task":"durable_boundary","payload":{"pause_reason":pause_reason},"node":state.next_node})
                write = asyncio.create_task(asyncio.to_thread(
                    tm.save_checkpoint, task.task_id, thread_id=thread_id,
                    step=state.step_count, node_name=state.next_node or "",
                    state={"graph_state": state.model_dump(mode="json"),
                           "graph_spec": getattr(graph, "execution_spec", None)},
                    metadata={"phase": "boundary_pause" if pause_reason else phase,
                              "resources":meter.resources() if meter else None,
                              "runtime_elapsed_seconds":meter.pool.elapsed_now() if meter else None,
                              "workspace_step": task.metadata.get("workspace_step"),
                              "workspace_revision": task.metadata.get("workspace_revision")}))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await asyncio.gather(write, return_exceptions=True)
                    raise
                if pause_reason:
                    return False
            token = checkpoint_observer.set(snapshot)
            try:
                if checkpoint and "graph_state" in checkpoint.state:
                    if checkpoint.metadata.get("phase") == "before_node":
                        raise RuntimeError("节点执行结果不确定，已停止自动恢复以避免重复外部副作用；请核对后新建任务。")
                    state = SynapseState.model_validate(checkpoint.state["graph_state"])
                    if meter:
                        meter.bind_checkpoint(state,checkpoint.metadata.get("resources"))
                    sp.set(state, "_api_key_role", execution_role.get())
                    state.deadline_ts = None
                    if (sp.get(state,"_interrupt") or {}).get("task") == "durable_boundary":
                        sp.pop(state,"_interrupt",None)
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
                _TASK_WORKDIR.reset(workdir_token)
                task_runtime.reset(runtime_token)
        result = await await_engine(drive())
        if meter:
            state = agent.sessions.get(thread_id)
            if state is not None:
                meter.observe(state)
                interruption = sp.get(state,"_interrupt") or {}
                if interruption.get("task") == "durable_boundary":
                    result = {**result,"pending":True,"pause_reason":interruption["payload"]["pause_reason"]}
            result = {**result,"resources":meter.resources()}
        return result

    async def exec_handler(task, checkpoint):
        if "workspace" not in task.metadata:
            return await execute_agent(task, checkpoint)
        from dataclasses import replace
        from pathlib import Path
        from app.durable_execution.workspace import TaskWorkspace
        from app.program.lifecycle import file_digest
        workspace = task.metadata["workspace"]
        from app.durable_execution.runtime import ResourcePool
        pool = ResourcePool(workspace)
        async def execute_step(step, dependencies, run):
            estimate_sources={}
            prompt = (f"总目标：{workspace['plan']['goal']}\n当前步骤：{step.goal}\n"
                      f"补充执行要求：{step.instructions}\n"
                      f"上游结果：{__import__('json').dumps(dependencies, ensure_ascii=False)}\n"
                      f"本步必须交付的文件：{__import__('json').dumps(step.outputs, ensure_ascii=False)}\n"
                      f"验收清单：{__import__('json').dumps(workspace['plan'].get('acceptance', []), ensure_ascii=False)}\n"
                      "仅完成当前步骤，复用已有上游结果，不重复执行其他步骤。结果必须如实说明验证情况。")
            policy = workspace["plan"].get("policy", {})
            prompt += f"\n执行深度：{policy.get('selected','direct')}。当前步骤输出保持简洁，不重复叙述上游结果。"
            comparison = workspace["plan"].get("comparison")
            if comparison and step.id in comparison["route_ids"] + [comparison["summary_id"]]:
                prompt += f"\n比较标准：{comparison['criteria']}。当前只做候选方案评估，不实施、不调用工具。区分事实、估计和待验证项；不得把估计当成实测收益。"
                if step.id in comparison["route_ids"]:
                    _, live_sources = await asyncio.to_thread(TaskWorkspace(tm).get,task.task_id)
                    for parent in step.depends_on:
                        for path,digest in live_sources["runs"].get(parent,{}).get("inputs",{}).items():
                            estimate_sources[path]={"step_id":parent,"sha256":digest}
                    prompt += "\n请只返回方案评估 JSON：{\"summary\":\"方案摘要\",\"scores\":{\"维度ID\":1到5或null},\"reasoning\":{\"维度ID\":\"依据与限制\"},\"references\":[\"实际引用的来源路径\"],\"risks\":[\"风险\"]}。"
                    prompt += "分数越高越符合目标，成本/风险按有利程度评分；未知填null，评分只是估计，不是实测。\n维度："+__import__('json').dumps(comparison.get("dimensions",[]),ensure_ascii=False)+"\n可引用的已读来源："+__import__('json').dumps(list(estimate_sources),ensure_ascii=False)
            from app.durable_execution.experiment import ExperimentSpec, experiment_prompt, evaluate_experiment
            experiment = workspace["plan"].get("experiment")
            spec = ExperimentSpec.model_validate(experiment) if experiment and experiment["step_id"] == step.id else None
            if spec:
                prompt += "\n" + experiment_prompt(spec)
            child = replace(task, thread_id=run["thread_id"], input={**task.input, "query": prompt, "mode":step.mode},
                            metadata={**task.metadata, "workspace_step": step.id, "workspace_revision": workspace["revision"]})
            saved = await asyncio.to_thread(tm.get_latest_checkpoint, task.task_id, child.thread_id)
            if saved and saved.thread_id != child.thread_id:
                saved = None
            meter=pool.meter(step.id)
            meter.read_only=step.mode == "inspect"
            result = await execute_agent(child, saved, meter)
            if result.get("error"):
                return result
            agent = agent_getter()
            state = agent.sessions.get(child.thread_id)
            from app.state_schema import sp
            if state is not None and (state.error or sp.get(state, "_truncated")):
                return {"error": state.error or "步骤执行尚未通过验证或已被截断"}
            root = Path(workspace["workdir"]).resolve()
            def evidence():
                artifacts, inputs = {}, {}
                for entry in getattr(state, "tool_calls_log", []):
                    for raw, digest in entry.get("inputs", {}).items():
                        path = Path(raw).resolve()
                        if path.is_relative_to(root):
                            inputs[str(path.relative_to(root))] = digest
                    for raw in entry.get("outputs", []):
                        path = Path(raw).resolve()
                        if entry.get("ok") and path.is_relative_to(root) and path.is_file():
                            artifacts[str(path.relative_to(root))] = file_digest(path)
                for raw in ([] if result.get("pending") else step.outputs):
                    path = (root / raw).resolve()
                    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size == 0:
                        raise ValueError(f"步骤缺少可验收产物：{raw}")
                    artifacts[str(path.relative_to(root))] = file_digest(path)
                return artifacts, {path: digest for path, digest in inputs.items() if path not in artifacts}
            artifacts, inputs = await asyncio.to_thread(evidence)
            measurement = await asyncio.to_thread(evaluate_experiment, spec, root / spec.evidence_path) if spec and not result.get("pending") else None
            assessment=None
            if comparison and step.id in comparison["route_ids"] and not result.get("pending"):
                from app.durable_execution.assessment import Dimension,parse_estimate
                assessment=parse_estimate(result.get("reply", ""),[Dimension.model_validate(item) for item in comparison.get("dimensions",[])],estimate_sources)
            return {**result, "artifacts": artifacts, "inputs": inputs, "experiment": measurement,"assessment":assessment}
        return await TaskWorkspace(tm).run(task, execute_step)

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
