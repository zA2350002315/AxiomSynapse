"""agent_engine/run_mixin.py — ToolAgent 运行生命周期与图构建。"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional

from app.config import get_config
from app.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.errors import SynapseError
from synapse_agent import (
    MaxStepsExceededError,
    SynapseGraph,
    SynapseState,
)
from synapse_agent.keys import (
    INTERRUPT_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
    LAST_USAGE_KEY, NODE_DETAIL_KEY, TOOL_CALL_KEY,
)
from app.mcp_adapter import MCPToolAdapter
from app.mcp_servers import build_adapters
from app import session_io
from app.graph_runtime import build_graph

logger = logging.getLogger("synapse_agent.agent_engine")


# 每轮 run 必须清零的 scratchpad 瞬态键（2026-09-22 重构：从 _run_impl 内手列 ~36 项
# 抽到模块级 frozenset，新增瞬态键只需在此加一行，避免漏清导致跨轮污染）。
# 注意：sp.pop 对彼此独立的键无顺序副作用，用 frozenset 遍历与原 tuple 遍历的最终
# scratchpad 状态完全一致；集合成员与原手列清单逐项核对一致（一个不多一个不少）。
# 动态前缀键（_sem_hits_<tool>）仍在 _run_prepare 内按前缀扫描，不列入此常量。
_TRANSIENT_SCRATCHPAD_KEYS = frozenset({
    # 本轮产物/日志类（跨轮必须清零，否则旧产物被当作本轮返回）
    "generated_images", "tools_used", "tool_calls_log", "thinking_logs",
    "_auto_program_result",
    "skills_used", "_engine_warns",
    "_truncated", "_empty_yield_streak",
    "_execution_strategy",
    "_acceptance_feedback_done",
    # 注：无工具档位键需清理——lite/full 状态机已整体移除（2026-09-06 路径乙：
    # schema 出口瘦身替代降档，恒注入全量，tools_md5 单一恒定，前缀天然稳定）。
    "_a2a_delegations", "_tool_tokens", "_quality_nudges", "_refusal_addressed",
    "_tool_seq",
    "total_tokens", "input_tokens",
    "cache_read_tokens", "cache_creation_tokens", "used_memories",
    "_hallucination_checked",
    "_unverified_answer", "plan_incomplete",
    "_tool_cache_hits", "_explore_reads",
    "_budget_hit",
    # 程序身份是**每轮瞬态**，由本函数下方按运行态重新注入
    # （program 参数 → program_id；baseline_pid → loop:pid）。若上一轮是
    # 程序运行、本轮是普通 loop 且 state 仍在内存（未走 restore 的剥离路径），
    # 残留的 _program_id 会让 ledger 把普通 loop 误归因到该程序名下。
    "_program_id", "_approved_call", "_program_budget", "_program_deadline", "_program_result", "_program_artifact", "_program_call_chain", "_program_child_wait",
    # 2026-09-06：last_usage/_last_model/last_tool_call 是**上轮/上次进程**
    # 的 LLM 账本残留。跨 run 不清 → 重启后 checkpoint 恢复的旧 usage 被
    # 首个不发 LLM 的节点（如多轮短路 planner）的 node_end 读到并 emit 到
    # trace/ledger → 幻影用量（实测 planner 事件带重启前 91198/77248）。
    # 新 run 的 LLM 调用（llm_node/planner 真调分支）会重新写这些键；
    # verify 门只读 tool_node 本轮刚写的 last_tool_call，不受影响。
    # resume（_resume_impl → app.resume）不经过本清理区，挂起续跑状态保留。
    LAST_USAGE_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
    # 2026-09-06 审查新增：循环/重复检测的 thread 级残留键。_recent_tool_sigs
    # （[dup] 3 连窗口）/_dup_sig（同签名只提示一次的去重标记）跨 run 不清 →
    # 新任务首几条调用会拿上轮残留签名误判"连打"（误注入改道提示）；它们与
    # _tool_seq/tool_calls_log 同为"本轮检测输入"，应每 run 从零累计。
    "_recent_tool_sigs", "_dup_sig",
    # 审批瞬态键（2026-09-11 Bug2）：均为"单次挂起/单批并行调用"语义，
    # 新用户消息 = 新运行，绝不跨轮继承。reject 路径 route_approval 已清
    # 一次；此处兜底覆盖 reject 后异常退出 / 步数超限中断 / 旧 checkpoint
    # 残留等路径——否则 _deferred_calls 里的剩余调用会在后续轮次被
    # tool_node 取出静默执行（等于绕过审批）。resume 走 _resume_impl，
    # 不经过本清理区，挂起续跑不受影响。
    TOOL_CALL_KEY, KEY_DEFERRED_CALLS, "_approval_receipt",
    "_chat_only", "_chat_only_hinted",
    KEY_PENDING_APPROVAL_NODE, KEY_PROGRAM_CALL_PENDING,
})


class RunMixin:
    async def start(self, which: str = "all") -> List[str]:
        """启动并初始化 MCP Servers、注册工具、组装图。返回注册的工具名。

        逐 server 容错：单个 MCP Server 启动失败（凭据/网络/目录问题）自动跳过，
        不影响其余 server 与整体引擎可用性。启动锁防并发重复初始化（ThreadingHTTPServer
        多线程下多个请求同时触发 ensure_agent 会导致工具重复注册）。
        """
        if self._started:
            return [s.name for s in self.registry.list_tools()]
        async with self._start_lock:
            if self._started:
                return [s.name for s in self.registry.list_tools()]
            self._adapters = build_adapters(self._env, which)
            ok: List[MCPToolAdapter] = []
            self._adapter_start_failed = {}
            semaphore = asyncio.Semaphore(4)

            async def _initialize(adapter):
                started = time.perf_counter()
                async with semaphore:
                    try:
                        await adapter.initialize()
                        return None, time.perf_counter() - started
                    except Exception as exc:  # noqa: BLE001 - 单 server 失败跳过
                        return exc, time.perf_counter() - started

            results = await asyncio.gather(*(_initialize(adapter) for adapter in self._adapters))
            for adapter, (last_exc, duration) in zip(self._adapters, results):
                if last_exc is None:
                    try:
                        adapter.register_to_synapse(self.registry)
                        self._apply_adapter_sensitive(adapter)
                    except Exception as exc:  # noqa: BLE001 - 单 server 失败跳过
                        last_exc = exc
                if last_exc:
                    logger.warning("[mcp] server 启动失败跳过（%.1fs）: %s", duration, last_exc)
                    logger.warning("[agent] server '%s' 启动失败，跳过（运行期将自动重连）: %s: %s", adapter.name, type(last_exc).__name__, str(last_exc)[:120])
                    # 不丢弃：登记为启动失败候选，下一轮 run 起按 30s 节流自动重连，
                    # 免去"单个 server 启动慢就必须重启后端"（2026-09-11 Bug1）
                    self._adapter_start_failed[adapter.name] = adapter
                    self._adapter_last_failure[adapter.name] = time.time()
                else:
                    logger.info("[mcp] server '%s' initialized in %.1fs", adapter.name, duration)
                    ok.append(adapter)
            self._adapters = ok
            # Build source -> adapter mapping for runtime reconnect
            self._adapter_by_source = {a.name: a for a in ok}
            if not ok:
                raise SynapseError("所有 MCP Server 均启动失败，Agent 引擎不可用")
            build_graph(self)
            self._started = True
            return [s.name for s in self.registry.list_tools()]



    async def close(self) -> None:
        for adapter in reversed(self._adapters):
            await adapter.close()
        # 启动失败/重连中失败的候选也兜底关闭（adapter.close 幂等；
        # initialize 失败时内部已关一次，此处防重连尝试后遗留句柄）
        for adapter in self._adapter_start_failed.values():
            await adapter.close()
        self._adapter_by_source.clear()
        self._adapter_start_failed.clear()
        self._adapter_reconnecting.clear()
        self._started = False



    async def __aenter__(self) -> "ToolAgent":
        await self.start()
        return self



    async def __aexit__(self, *exc: Any) -> None:
        await self.close()



    async def run(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
        mode: str = "code",
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        会话级并发锁：同一 thread_id 的并发请求排队执行（防 state 竞态/实例变量互踩）。
        """
        async with self._lock_for(thread_id):
            result = await self._run_impl(
                thread_id, user_message, stream=stream,
                on_token=on_token, on_reasoning=on_reasoning, model=model,
                mode=mode,
            )
            if (mode not in ("ask", "inspect") and self.scene_hint != "dialogue"
                    and isinstance(result, dict)):
                result = await self._capture_auto_program_result(thread_id, result)
            return result



    async def _run_impl(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
        mode: str = "code",
        app: Optional["SynapseGraph"] = None,
        program: Optional[Dict[str, Any]] = None,
        baseline_pid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        ``stream=True`` 时 LLM 增量经 ``on_token``（content，同步回调，工作线程执行）
        与 ``on_reasoning``（思考通道）实时上抛——只上抛最终回答轮的文本增量，
        工具调用轮不流式。空串语义：content 通道 = 轮次重置、reasoning 通道 = 思考段重置。

        并发隔离（2026-09-11）：程序运行上下文经参数传入，不再读写实例级
        ``self.app`` / ``self.graph_spec`` / ``self._in_program_run`` / ``self._program_run``
        / ``self._baseline_pid``——否则并发默认 loop 会读到程序 run 的拓扑与预算，
        被错误注入 ``_program_id``/预算护栏（跨会话污染）。
        - ``app``：本轮使用的图（程序 run 传局部图；缺省用 ``self.app`` 默认图）。
        - ``program``：``{program_id, budget}``，非空即程序 run → 抑制路由前置 +
          注入预算/身份。
        - ``baseline_pid``：摊销基线 run（默认 loop 但不得再路由进程序），打
          ``loop:<pid>`` 账本标签。
        """
        # 纯重构（2026-09-22）：原 ~280 行上帝方法拆为 prepare → loop → cleanup 三段。
        # 行为不变：prepare 内的早返回（引擎未初始化 / 挂起待审批）仍在 try/finally
        # 之前返回，与原代码一致；loop 的异常处理原样保留；cleanup 即原 finally 块。
        prepared = await self._run_prepare(
            thread_id, user_message=user_message,
            stream=stream, on_token=on_token, on_reasoning=on_reasoning,
            model=model, app=app, program=program, baseline_pid=baseline_pid,
        )
        if isinstance(prepared, dict):
            return prepared
        _app, state = prepared
        try:
            return await self._run_loop(
                thread_id, user_message,
                model=model, mode=mode, app=app, program=program,
                baseline_pid=baseline_pid,
                _app=_app, state=state,
            )
        finally:
            self._run_cleanup()
            # 任务5：异常/取消路径也要注销活跃会话标记（正常路径在 _finalize 已注销）
            try:
                from app import session_checkpoint as _sc
                _sc.unregister_active_session(thread_id)
            except Exception:  # noqa: BLE001
                pass

    async def _run_prepare(
        self,
        thread_id: str,
        *,
        stream: bool,
        on_token: Optional[Callable[[str], None]],
        on_reasoning: Optional[Callable[[str], None]],
        model: Optional[str],
        app: Optional["SynapseGraph"],
        program: Optional[Dict[str, Any]],
        baseline_pid: Optional[str],
        user_message: str = "",
    ):
        """准备阶段：解析图/状态、恢复挂起、清理上轮瞬态、注入本轮身份。

        返回 ``(_app, state)`` 供主循环使用；若需提前结束（引擎未初始化 /
        挂起待审批）则直接返回错误 dict，由 ``_run_impl`` 原样上抛。
        """
        _app = app if app is not None else self.app
        if _app is None:
            return {"error": "引擎未初始化（start() 未调用）"}
        state = self.sessions.get(thread_id)
        if state is None:
            # 从持久化恢复（长程任务：重启后消息历史/挂起态仍在）
            state = await session_io.restore_session(self, thread_id)
        if sp.get(state, INTERRUPT_KEY):
            if self._approval_timed_out(state):
                waiting = sp.get(state, "_program_child_wait")
                if waiting and "result" not in waiting:
                    await self.resume(waiting["thread_id"], decision="reject", note="父任务审批已超时")
                # 审批挂起超时（2026-09-11 Bug3）：自动拒绝作废，按新消息继续跑，
                # 不再把会话永久卡在"请先审批"。下方 sanitize 会清掉未配对的
                # assistant(tool_calls)。
                _ttl = int(float(get_config().hitl.approval_timeout_s or 0))
                self._clear_pending_approval(state)
                state.max_steps = self.max_steps
                state.messages.append({
                    "role": "system",
                    "content": (f"⚠ 上一条工具审批等待超过 {_ttl}s 未响应，"
                                "已自动拒绝作废；以下按新的请求继续执行。"),
                })
                self._thread_apps.pop(thread_id, None)
                session_io.persist_session(self, thread_id, state)
            else:
                return {"error": f"thread '{thread_id}' 处于挂起状态，请先审批（/api/resume）"}
        else:
            state.max_steps = self.max_steps  # 运行时同步最新步数上限（set_max_steps 即时生效）
        # 2026-09-22 安全止血：注入当前请求的 API Key 角色到 state，供工具执行层做权限检查。
        # None = 本机免认证访问（不受限制），"restricted"/"admin" = API Key 认证的角色。
        from app.security.context import execution_role
        sp.set(state, "_api_key_role", execution_role.get())
        role_prompt = getattr(self, "role_system_prompt", "")
        if role_prompt and not any(m.get("role") == "system" and m.get("content") == role_prompt for m in state.messages):
            state.messages.insert(0, {"role": "system", "content": role_prompt})
        # 中断/取消后可能残留未配对 assistant(tool_calls)，下次喂给 LLM 会 400；
        # 无论窗口是否裁剪都先做一轮尾部清理。
        session_io.sanitize_messages(state)
        self._stream_cb_ctx.set(on_token if stream else None)
        self._reasoning_cb_ctx.set(on_reasoning if stream else None)
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        # trace_id 系统性注入：以完整 thread_id 作为 trace_id（非 thread_id[-8:] 截断），
        # 经 contextvars 在 asyncio 任务内自动传播到子代理/工具/LLM 调用的日志。
        from app.tracing import set_trace_id as _set_trace_id
        _set_trace_id(thread_id)
        from app.file_snapshot import set_thread_id as _set_snap_thread
        _set_snap_thread(thread_id)
        # 会话级依赖注入：session_info 等 ctx 工具经 ContextVar 读本线程状态
        # （ctx.model 曾在此被赋值共享 ToolContext——并发会话交叉覆盖 + 无消费方
        # （session_info 已直接读 _run_model_ctx），已删除，竞态根除）
        # 步数熔断按「单轮任务」计：清零历史累计，避免 thread 用久后 step_count
        # 跨轮/跨重启累积到 max_steps 导致该会话永久熔断（multi-day 持久化引入的回归）。
        # 挂起续跑（resume）不改 step_count，同一任务的续跑仍受总步数约束防死循环。
        state.step_count = 0
        # 上一轮节点失败（state.error）不跨轮：新用户消息 = 新运行。此前不清会让
        # 出错线程的下一次提问带着旧错误直接瞬杀（2026-09-06 diag-crypto-p3 实测，
        # llm_node 400 后 error 残留在 checkpoint，续问必复现同错误）。
        state.error = None
        state.done = False
        state.final_output = None
        state.next_node = None
        state.tool_calls = None
        state.parallel_groups = []
        # MCP dead-group auto-recovery: only wait for groups this run can use.
        if program:
            reconnect_sources = {
                source for node in program.get("artifact", {}).get("nodes", [])
                if node.get("tool") and (source := self.registry.tool_source(node["tool"]))
            }
        else:
            lookup = thread_id.rsplit(":sub:", 1)[0] if ":sub:" in thread_id else thread_id
            groups = self._thread_tool_groups.get(lookup, self.active_groups)
            reconnect_sources = set(groups) if groups is not None else None
        await self._try_reconnect_dead_adapters(reconnect_sources)
        # U1/U3: 新一轮重置重规划预算与连续失败计数（防跨轮累计锁死）
        sp.set(state, "_replan_count", 0)
        # _compress_count 不在此重置：跨轮续跑（步数超限/继续）时保留累积，
        # 达到阈值触发 context_reset；任务正常完成时由 final_node 清零。
        sp.set(state, "_tool_fail_streak", 0)
        # U2: 重置验证门计数与残留标志
        sp.set(state, "_verify_attempts", 0)
        sp.pop(state, "_verify_issue", None)
        sp.pop(state, "_verify_exhausted", None)
        sp.pop(state, "verify_warnings", None)
        # 清理上轮产物字段，避免跨轮/跨窗口污染（如 generated_images 被持久化后，
        # 新窗口继续同一 thread 时把旧图再次当成本轮产物返回）。
        # 注意：_tool_seq 必须逐轮清理——不清理会让异常序列检测
        # 把历史轮调用算进"最近4次/累计8次"造成跨轮误报误锁。
        # 同批跨轮泄漏（第二批）：_refusal_checked/_hallucination_checked 是
        # first-turn-only 纠正开关；
        # total_tokens/input_tokens/cache_* 是"本轮"指标，跨轮累积即口径错误；
        # used_memories 残留会让上轮记忆在本轮重复收 feedback。
        for _turn_key in _TRANSIENT_SCRATCHPAD_KEYS:
            sp.pop(state, _turn_key, None)
        # 动态前缀清理：_sem_hits_<tool> 是语义锁累计计数（键名含工具名无法在显式
        # 清单列全）。跨 run 不清 → 上轮任务计数残留会把新任务推到锁阈值（例：任务 A
        # 累计 4 次未锁，任务 B 同 thread 再调该工具 1 次即 tot=5 误锁）。与 _tool_seq
        # 同为检测输入，每 run 归零。列表推导复制键集避免遍历中改 dict。
        for _sk in [k for k in state.scratchpad if k.startswith("_sem_hits_")]:
            sp.pop(state, _sk, None)
        # Agent 即编译器：把本次运行的「程序身份」打进 scratchpad，供 ledger 按
        # program_id 归因（SynapseState 无 meta 字段，主路径靠 scratchpad）。
        # baseline 运行（默认 loop 跑同任务）打 "loop:<pid>" 标签，作摊销真分母。
        # 2026-09-11 并发修复：身份经参数传入，不读实例级 _program_run/_baseline_pid
        # （否则并发默认 loop 会被误归因到别会话正在跑的程序）。
        if program:
            sp.set(state, "_program_id", program["program_id"])
            if program.get("artifact"):
                sp.set(state, "_program_artifact", program["artifact"])
            sp.set(state, "_program_call_chain", program.get("call_chain", []))
        elif baseline_pid:
            sp.set(state, "_program_id", "loop:" + baseline_pid)
        # 任务5：会话检查点 —— 新消息开始时标记 running（供崩溃恢复检测）
        try:
            from app import session_checkpoint as _sc
            _sc.mark_running(thread_id, state, summary=user_message[:120])
            _sc.register_active_session(thread_id, state)
        except Exception:  # noqa: BLE001
            pass
        return _app, state

    async def _run_loop(
        self,
        thread_id: str,
        user_message: str,
        *,
        model: Optional[str],
        mode: str,
        app: Optional["SynapseGraph"],
        program: Optional[Dict[str, Any]],
        baseline_pid: Optional[str],
        _app: "SynapseGraph",
        state: "SynapseState",
    ) -> Dict[str, Any]:
        """主循环：压缩/路由/注入用户消息/跑图/收尾，含全部原异常处理分支。"""
        try:
            # 1. 历史摘要压缩
            await self._prepare_history(state)

            # 2. 程序路由判断（命中程序则直接走编译路径返回）
            self._apply_run_params(state, mode, program)
            program_result = None if mode in ("ask","inspect") else await self._check_program_routing(
                user_message, thread_id, model, program, baseline_pid
            )
            if program_result is not None:
                return program_result

            # 3. 处理用户消息（孤儿收尾 + 追加 + 内存上限 + 偏好捕获）
            self._handle_user_message(state, thread_id, user_message)


            # 5. 运行图
            final = await self._run_graph(_app, state, app, thread_id)

            return self._finalize(thread_id, final)
        except asyncio.CancelledError:
            self._handle_cancelled(state, thread_id)
            raise
        except MaxStepsExceededError as _mse:
            return self._handle_max_steps_exceeded(_mse, state, thread_id)
        except Exception as exc:
            return self._handle_run_exception(exc, state, thread_id)

    async def _prepare_history(self, state: "SynapseState") -> None:
        """仅在上下文压力下压缩历史；交接失败时恢复原文。"""
        original = list(state.messages)
        old_summary = state.history_summary
        dropped = session_io.trim_history(state, token_budget=session_io.effective_context_budget(self))
        if not dropped:
            return
        try:
            await session_io.compress_history(self, state, dropped)
            if state.history_summary == old_summary:
                state.messages = original
        except asyncio.CancelledError:
            state.messages = original
            raise
        except Exception as exc:  # noqa: BLE001
            state.messages = original
            logger.warning("[engine] 历史摘要压缩失败: %s", exc)
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)

    async def _check_program_routing(
        self,
        user_message: str,
        thread_id: str,
        model: Optional[str],
        program: Optional[Dict[str, Any]],
        baseline_pid: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """程序路由判断：命中已注册程序或可自动编译的任务则走编译路径。"""
        if not (self.enable_program_routing and not program and not baseline_pid
                and self.scene_hint != "dialogue"):
            return None

        _pid = self._route_program(user_message)
        if _pid:
            return await self._exec_program(_pid, thread_id, user_message, model=model)

        # New tasks run normally; eligible successful traces are captured after the run.
        return None

    def _handle_user_message(
        self, state: "SynapseState", thread_id: str, user_message: str
    ) -> None:
        """处理用户消息：孤儿收尾 + 追加消息 + 内存上限检查 + 偏好捕获。"""
        # 孤儿 user 收尾：上轮中断遗留的"无 assistant 回复 user"与新消息隔离
        session_io.seal_orphan_user(state)
        state.messages.append({"role": "user", "content": user_message})

        # 长会话内存上限：条数超阈值时自动摘要/裁剪
        try:
            from app.agent_engine.message_manager import enforce_message_cap
            asyncio.create_task(enforce_message_cap(self, state))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[engine] 消息上限检查失败（不影响主流程）: %s", exc)

        # 用户指令/偏好捕获（协作线程跳过）
        if thread_id.startswith("collab-"):
            return
        try:
            from app.memory_store import capture_user_directive
            _cap = capture_user_directive(user_message)
            if _cap:
                self._memory.add("preference", _cap, importance=4,
                                 source="user", evidence=_cap)
                logger.info("[memory:%s] 捕获用户指令/偏好：%s", thread_id[-8:], _cap[:60])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[engine] 产物捕获失败: %s", exc)

    def _apply_run_params(
        self, state: "SynapseState", mode: str, program: Optional[Dict[str, Any]]
    ) -> None:
        """应用运行参数：程序预算 + 对话模式 + 墙钟时间限制。"""
        # 程序运行期预算注入
        if program:
            _b = program["budget"]
            if _b.get("max_steps"):
                state.max_steps = min(state.max_steps, int(_b["max_steps"])) if state.max_steps > 0 else int(_b["max_steps"])
            if _b.get("max_tokens") or _b.get("deadline_s"):
                sp.set(state, "_program_budget", {
                    "max_tokens": int(_b.get("max_tokens", 0) or 0),
                    "deadline_s": int(_b.get("deadline_s", 0) or 0),
                })
            if _b.get("deadline_s"):
                sp.set(state, "_program_deadline", time.monotonic() + int(_b["deadline_s"]))

        # 纯对话(Ask)模式：摘除全部工具 schema
        if mode == "ask":
            sp.set(state, "_chat_only", True)

        # 墙钟时间限制
        _wall = float(os.environ.get("SA_RUN_WALL_LIMIT", "0"))
        if program and program.get("budget", {}).get("deadline_s"):
            _program_wall = float(program["budget"]["deadline_s"])
            _wall = min(_wall, _program_wall) if _wall > 0 else _program_wall
        state.deadline_ts = time.monotonic() + _wall if _wall > 0 else None

    async def _run_graph(
        self,
        _app: "SynapseGraph",
        state: "SynapseState",
        app: Optional["SynapseGraph"],
        thread_id: str,
    ) -> Dict[str, Any]:
        """运行图并处理结果：挂起的程序图记录到 _thread_apps。"""
        final = await _app.run(state)
        if app is not None and sp.get(final, INTERRUPT_KEY):
            self._thread_apps[thread_id] = app
        elif app is not None:
            self._thread_apps.pop(thread_id, None)
        return final

    def _handle_cancelled(self, state: "SynapseState", thread_id: str) -> None:
        """处理用户取消：清理残留消息，避免下次请求 LLM 400。"""
        session_io.sanitize_messages(state)
        sp.pop(state, TOOL_CALL_KEY, None)
        state.tool_calls = None
        sp.pop(state, NODE_DETAIL_KEY, None)
        session_io.persist_session(self, thread_id, state)
        from app import session_checkpoint
        try:
            session_checkpoint.mark_interrupted(thread_id, state)
        except Exception as exc:
            logger.warning("取消会话的恢复状态保存失败: %s", exc)
        finally:
            session_checkpoint.unregister_active_session(thread_id)

    def _handle_max_steps_exceeded(
        self, _mse: Exception, state: "SynapseState", thread_id: str
    ) -> Dict[str, Any]:
        """处理步数/时间超限：尽量返回已有进展，提示用户可续跑。"""
        _by_wall = getattr(_mse, "reason", "max_steps") == "wall_clock_deadline"
        _limit_txt = "本轮时间上限" if _by_wall else f"本轮最大执行步数（{self.max_steps}）"

        last = ""
        for m in reversed(state.messages):
            if m.get("role") == "assistant" and m.get("content"):
                last = m["content"]
                break

        _pending = [s for s in (state.plan or [])
                    if isinstance(s, dict) and not s.get("done")]
        hint = (f"\n\n⚠ 已达{_limit_txt}，任务未完整结束。"
                + (f"进度已存档：剩 {len(_pending)} 步未完成——回复「继续」即可带着"
                   "全新步数预算从断点接着跑。" if _pending else
                   "回复「继续」可从断点续跑（或调大「最大步数」后重跑）。"))

        state.final_output = (last + hint) if last else (
            f"⚠ 已达{_limit_txt}，任务未完成。回复「继续」可从断点续跑。")
        sp.set(state, "_truncated", True)
        return self._finalize(thread_id, state)

    def _handle_run_exception(
        self, exc: Exception, state: "SynapseState", thread_id: str
    ) -> Dict[str, Any]:
        """处理运行异常：清理残留，给出友好提示。"""
        session_io.sanitize_messages(state)
        sp.pop(state, TOOL_CALL_KEY, None)
        state.tool_calls = None
        err_msg = f"{type(exc).__name__}: {exc}"
        logger.info(f"[engine:{thread_id[-8:]}] 运行异常: {err_msg}")

        if "context" in err_msg.lower() and ("length" in err_msg.lower() or "exceed" in err_msg.lower() or "window" in err_msg.lower()):
            state.final_output = (
                "⚠ 任务上下文超限，执行已中断。\n\n"
                "建议：\n"
                "1. 开启「历史摘要压缩」（设置面板 → 运行参数）\n"
                "2. 或新建会话后重试\n"
                "3. 长任务可分拆为多轮对话"
            )
        else:
            state.final_output = f"⚠ 执行出错：{err_msg[:200]}"

        sp.set(state, "_truncated", True)
        state.error = err_msg
        return self._finalize(thread_id, state)

    def _run_cleanup(self) -> None:
        """清理阶段：复位本轮 ContextVar（原 _run_impl 的 finally 块，异常/正常均执行）。"""
        self._stream_cb_ctx.set(None)
        self._reasoning_cb_ctx.set(None)
        self._run_model_ctx.set(None)
        self._thread_id_ctx.set("")  # 2026-09-02 审计修复：thread_id 此前漏清
        from app.tracing import set_trace_id as _clear_trace_id
        _clear_trace_id(None)



    def _active_model(self) -> str:
        """当前轮次使用的模型名（/api/chat 传入覆盖，否则引擎实例默认）。

        回落链：本轮显式 model（_run_model_ctx）→ 引擎实例默认 model
        （构造时由 server.py 传入 configured_default_model()）。**不在取模型处加兜底/
        默认值**——model 必须在源头（ToolAgent 构造）设对，否则是构造点 bug，不该用
        `or` 掩盖。graph_runtime 的 llm_node/planner 直接调本方法，依赖 self.model
        已被正确初始化。
        """
        return self._run_model_ctx.get() or self.model



    def _spawn_bg(self, data: Any) -> "asyncio.Task":
        """治理后的后台任务派发（2026-09-02 审计修复）。

        原实现 `loop.create_task(coro)` 直接创建：无并发上限（大量结束请求瞬间堆积）、
        无超时的后台任务、失败静默丢弃（无法观测）。
        本方法用信号量限流 + 超时护栏 + 失败计数，让后台任务可控、可观测、不拖垮会话。

        `data` 兼容两种形态：可直接 await 的 coroutine/awaitable，或返回 awaitable 的
        可调用对象（coro 在任务内延迟求值，最外层在事件循环内完成，避免在同步方法
        `_finalize` 里构造协程带来的资源泄漏告警）。
        """
        async def _guarded() -> None:
            sem = await _acquire_or_skip()   # 并发满直接返回，不占槽
            if sem is None:
                return
            try:
                awaitable = data() if callable(data) else data
                # 用 asyncio.timeout 而非 wait_for：wait_for 会把 awaitable 再包一层
                # Task，凭空多占一次事件循环分片——快后台任务（如 ScriptedLLM 下无挂起的
                # 后台任务）会在 asyncio.run 拆解前被取消而落不了库。timeout 只
                # 监视而不新增 task 层，同一分片内即可跑完，同时保留超时护栏。
                async with asyncio.timeout(self._bg_timeout):
                    await awaitable
            except Exception as exc:  # noqa: BLE001 - 后台任务失败不影响主流程，只计数
                logger.warning("[engine] 后台任务失败: %s", exc)
                self._bg_failures += 1
            finally:
                sem.release()

        async def _acquire_or_skip():
            if self._bg_sem is None:
                self._bg_sem = asyncio.Semaphore(self._bg_max)
            if self._bg_sem.locked():
                # 并发已满：限时等待，超时则跳过并计数（治理的一部分）
                try:
                    await asyncio.wait_for(self._bg_sem.acquire(), timeout=self._bg_timeout)
                    return self._bg_sem
                except Exception:  # noqa: BLE001 - 并发满/超时获取不到 → 跳过
                    self._bg_skipped += 1
                    return None
            # 有可用并发额度：直接获取。此处刻意**不用 wait_for**——信号量未满时
            # `await acquire()` 全程无挂起，能让任务体在同一个 loop 分片内继续跑完
            # （否则多一重 wait_for 解析会把快后台任务推迟到 run 拆解后才执行）。
            await self._bg_sem.acquire()
            return self._bg_sem

        task = asyncio.get_running_loop().create_task(_guarded())
        self._bg_tasks.add(task)            # 持有强引用防 GC（原行为）
        task.add_done_callback(self._bg_tasks.discard)
        return task



    async def resume(
        self, thread_id: str, decision: str = "approve", note: Optional[str] = None,
        model: Optional[str] = None, *, approval_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """人类审批回执：approve / reject / 修正意见。会话级并发锁：与 run 串行化。"""
        async with self._lock_for(thread_id):
            result = await self._resume_impl(
                thread_id, decision=decision, note=note, model=model, approval_id=approval_id,
            )
            if approval_id and "reply" in result and not result.get("approval_closed"):
                state = self.sessions[thread_id]
                receipt = sp.get(state, "_approval_receipt") or {}
                if receipt.get("approval_id") != approval_id:
                    sp.set(state, "_approval_receipt", {
                        "approval_id": approval_id,
                        "result": dict(result),
                    })
                    session_io.persist_session(self, thread_id, state)
            return result



    async def _resume_impl(
        self, thread_id: str, decision: str = "approve", note: Optional[str] = None,
        model: Optional[str] = None, *, approval_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """人类审批回执：approve / reject / 修正意见。"""
        # 程序局部图挂起 → 必须在同一张图上续跑（2026-09-11 并发修复：程序 run
        # 不再改写 self.app，挂起的程序 run 用 self.app 续跑会换错拓扑）
        state = self.sessions.get(thread_id)
        if state is None:
            state = await self.saver.load(thread_id)
            if state is not None:
                self.sessions[thread_id] = state
        if state is None or "_interrupt" not in state.scratchpad:
            if approval_id is not None:
                receipt = (sp.get(state, "_approval_receipt") or {}) if state is not None else {}
                if approval_id and receipt.get("approval_id") == approval_id:
                    return receipt["result"]
                return {"reply": "这项审批已处理或已失效。", "approval_closed": True}
            return {"error": f"thread '{thread_id}' 无挂起状态"}
        intr = sp.get(state, INTERRUPT_KEY)
        if approval_id is not None:
            current_approval = self._pending_approval_result(state)
            if approval_id != current_approval["approval_id"]:
                return current_approval
        if intr.get("task") == "program_approval":
            waiting = sp.get(state, "_program_child_wait")
            if not waiting:
                return {"error": "缺少待审批子程序记录，请检查执行状态"}
            child_id = waiting["thread_id"]
            expired = self._approval_timed_out(state)
            if expired:
                decision, note = "reject", "父任务审批已超时"
            if "result" not in waiting:
                child = self.sessions.get(child_id) or await self.saver.load(child_id)
                if child is None:
                    return {"error": "子程序检查点不可用，审批未执行"}
                if sp.get(child, INTERRUPT_KEY):
                    child_result = await self.resume(
                        child_id, decision=decision, note=note, model=model,
                        approval_id=waiting.get("pending", {}).get("approval_id"),
                    )
                else:
                    if not child.error and (child.next_node or not child.final_output or sp.get(child, "_truncated")):
                        return {"error": "子程序尚未完成，需先检查执行状态，不能重复放行或重放"}
                    child_result = {"reply": child.final_output or "", "error": child.error,
                                    "program": sp.get(child, "_program_result"),
                                    "step_count": child.step_count, "total_tokens": child.total_tokens}
                if child_result.get("pending"):
                    waiting["pending"] = child_result
                    intr["payload"]["tool_call"] = child_result.get("tool_call")
                    intr["approval_id"] = child_result["approval_id"]
                    intr["requested_at"] = child_result.get("requested_at")
                    await self.saver.save(thread_id, state)
                    return self._finalize(thread_id, state)
                waiting["result"] = child_result
                await self.saver.save(thread_id, state)
            if decision == "reject":
                self._clear_pending_approval(state)
                self._thread_apps.pop(thread_id, None)
                state.error = f"Human rejected (program_approval): {note or '用户拒绝子程序执行'}"
                return self._finalize(thread_id, state)
        _app = self._thread_apps.get(thread_id)
        if _app is None and sp.get(state, "_program_artifact"):
            from app.program.schema import ProgramArtifact
            try:
                artifact = ProgramArtifact.model_validate(sp.get(state, "_program_artifact"))
                changed = await asyncio.to_thread(self._check_program_rot, artifact)
                if changed:
                    return {"error": f"程序恢复前环境已变化：{changed}"}
                _app = build_graph(self, spec=artifact.to_graph_spec(), assign_global=False)
            except Exception as exc:
                return {"error": f"无法恢复程序执行快照：{exc}"}
            self._thread_apps[thread_id] = _app
        _app = _app or self.app
        if _app is None:
            return {"error": "引擎未初始化"}
        if self._approval_timed_out(state):
            # 迟到的审批回执（2026-09-11 Bug3）：挂起已超时作废，绝不能再放行
            # 工具执行——直接清理挂起态并返回错误。
            _ttl = int(float(get_config().hitl.approval_timeout_s or 0))
            _call = sp.get(state, INTERRUPT_KEY, {}).get("payload", {}).get("tool_call") or {}
            self._clear_pending_approval(state)
            self._thread_apps.pop(thread_id, None)
            session_io.persist_session(self, thread_id, state)
            message = (f"审批已超时（>{_ttl}s 未响应），"
                       f"操作 '{_call.get('action') or _call.get('name') or '?'}' 已自动作废，请重新发起")
            if approval_id is not None:
                return {"reply": message}
            return {"error": message}
        from app.security.context import execution_role
        sp.set(state, "_api_key_role", execution_role.get())
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        from app.tracing import set_trace_id as _set_trace_id
        _set_trace_id(thread_id)
        from app.file_snapshot import set_thread_id as _set_snap_thread
        _set_snap_thread(thread_id)
        try:
            final = await _app.resume(state, decision=decision, note=note)
            if sp.get(final, INTERRUPT_KEY) is None:
                self._thread_apps.pop(thread_id, None)  # 挂起链结束
            result = self._finalize(thread_id, final)
            pid = sp.get(final, "_program_id")
            if pid and not pid.startswith("loop:") and decision != "reject":
                return await self._verify_program_run(pid, thread_id, result)
            if decision != "reject":
                return await self._capture_auto_program_result(thread_id, result)
            return result
        finally:
            # ContextVar 全部复位（此前只复位 model——thread/stream 残留会
            # 泄漏到同一 task 的后续代码）
            self._run_model_ctx.set(None)
            self._stream_cb_ctx.set(None)
            self._reasoning_cb_ctx.set(None)
            self._thread_id_ctx.set("")
            from app.tracing import set_trace_id as _clear_trace_id
            _clear_trace_id(None)



    async def _parallel_subrun(self, parent_id: str, task: str, budget: int = 0) -> str:
        """U4: 并发子任务执行单元。为单个子任务构建独立子图（复用主图节点闭包，独立 SynapseState），
        跑至产出 final_output 后返回结果文本。子图禁用 HITL 挂起与流式上抛，避免卡死/污染主图。"""
        import uuid
        sub = SynapseState(
            thread_id=f"{parent_id}:sub:{uuid.uuid4().hex[:8]}",
            messages=[{"role": "user", "content": task}],
            max_steps=budget,
        )
        from app.security.context import execution_role
        sp.set(sub, "_api_key_role", execution_role.get())
        sp.set(sub, "_subgraph", True)  # 子图标志：禁用 HITL 挂起 + 流式 token 上抛
        fns = self._node_fns
        sub_app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=None)
        sub_app.add_node("llm_node", fns["llm_node"])
        sub_app.add_node("tool_node", fns["tool_node"])
        if fns.get("verify_node"):
            sub_app.add_node("verify_node", fns["verify_node"])
        sub_app.add_node("final_node", fns["final_node"])
        sub_app.add_router("llm_node", fns["route_llm"])
        sub_app.add_router("tool_node", fns["route_tool"])
        if fns.get("route_verify"):
            sub_app.add_router("verify_node", fns["route_verify"])
        sub_app.set_entry_point("llm_node")
        try:
            res = await sub_app.run(sub)
            out = res.final_output
            if not out:
                for m in reversed(res.messages):
                    if m.get("role") == "assistant" and m.get("content"):
                        out = m["content"]
                        break
            return out or "(子任务无结果)"
        except Exception as exc:  # noqa: BLE001 - 单路失败不影响其他并行路
            return f"[子任务运行失败] {task}: {type(exc).__name__}: {exc}"



    def _build_graph(self) -> None:
        """向后兼容别名：原 _build_graph 已外置为 app.graph_runtime.build_graph。

        保留以兼容测试与脚本中 ``agent._build_graph()`` 的调用（行为等价）。
        """
        return build_graph(self)



    def _load_graph_spec(self) -> dict:
        """U5: 加载图拓扑配置。优先读取 app/graph_config.json；缺失/解析失败则用内置默认。

        拓扑（节点/边/router）由此定义；handler 因是闭包无法纯 JSON 序列化，
        故由代码/技能注册（详见 _build_graph 内的 _HANDLERS 映射），符合 LangGraph 式
        「配置描述拓扑 + 代码注册行为」的行业标准折中。技能可通过改写 graph_config.json
        的 nodes/edges 段调整图结构（handler 需在 _HANDLERS 中预注册）。
        """
        default_spec = {
            "version": 1,
            "entry_default": "planner_node",
            "entry_no_plan": "llm_node",
            "nodes": [
                {"id": "planner_node", "handler": "planner_node", "router": "route_planner"},
                {"id": "llm_node", "handler": "llm_node", "router": "route_llm", "max_retries": 1},
                {"id": "approval_node", "handler": "approval_node", "router": "route_approval"},
                {"id": "tool_node", "handler": "tool_node", "router": "route_tool"},
                {"id": "verify_node", "handler": "verify_node", "router": "route_verify", "condition": "verification"},
                {"id": "fan_node", "handler": "fan_node", "router": "route_fan"},
                {"id": "final_node", "handler": "final_node"},
            ],
            "edges": [],
            "extensions": [],
        }
        try:
            import json as _json
            from pathlib import Path as _Path
            p = _Path(__file__).resolve().parents[1] / "graph_config.json"
            if p.exists():
                with p.open(encoding="utf-8") as _f:
                    spec = _json.load(_f)
                if isinstance(spec, dict) and "nodes" in spec:
                    return spec
        except Exception as exc:  # noqa: BLE001 - 配置不可用时回退默认，不阻塞引擎启动
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        return default_spec

