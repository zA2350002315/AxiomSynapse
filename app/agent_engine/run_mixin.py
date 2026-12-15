"""agent_engine/run_mixin.py — ToolAgent 运行生命周期与图构建。"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional

from app.config import get_config
from app.services.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.infra.errors import SynapseError
from synapse_agent import (
    MaxStepsExceededError,
    SynapseGraph,
    SynapseState,
)
from synapse_agent.keys import (
    INTERRUPT_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
    LAST_USAGE_KEY, NODE_DETAIL_KEY, TOOL_CALL_KEY,
)
from app.mcp.adapter import MCPToolAdapter
from app.mcp.servers import build_adapters
from app.memory import session_io
from app.graph_runtime import build_graph

logger = logging.getLogger("synapse_agent.agent_engine")

_TRANSIENT_SCRATCHPAD_KEYS = frozenset({
    "generated_images", "tools_used", "tool_calls_log", "thinking_logs",
    "_auto_program_result",
    "skills_used", "_engine_warns",
    "_truncated", "_empty_yield_streak",
    "_execution_strategy",
    "_acceptance_feedback_done",
    "_a2a_delegations", "_tool_tokens", "_quality_nudges", "_refusal_addressed",
    "_tool_seq",
    "total_tokens", "input_tokens",
    "cache_read_tokens", "cache_creation_tokens", "used_memories",
    "_hallucination_checked",
    "_unverified_answer", "plan_incomplete",
    "_tool_cache_hits", "_explore_reads",
    "_budget_hit",
    "_program_id", "_approved_call", "_program_budget", "_program_deadline", "_program_result", "_program_artifact", "_program_call_chain", "_program_child_wait",
    LAST_USAGE_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
    "_recent_tool_sigs", "_dup_sig",
    TOOL_CALL_KEY, KEY_DEFERRED_CALLS, "_approval_receipt",
    "_chat_only", "_chat_only_hinted",
    KEY_PENDING_APPROVAL_NODE, KEY_PROGRAM_CALL_PENDING,
})

class RunMixin:
    async def start(self, which: str = "all") -> List[str]:
        """启动并初始化 MCP Servers、注册工具、组装图。返回注册的工具名。"""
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
                    self._adapter_start_failed[adapter.name] = adapter
                    self._adapter_last_failure[adapter.name] = time.time()
                else:
                    logger.info("[mcp] server '%s' initialized in %.1fs", adapter.name, duration)
                    ok.append(adapter)
            self._adapters = ok
            self._adapter_by_source = {a.name: a for a in ok}
            if not ok:
                logger.info("[mcp] 未挂载任何外部 MCP Server，使用本地核心工具启动")
            build_graph(self)
            self._started = True
            return [s.name for s in self.registry.list_tools()]

    async def close(self) -> None:
        for adapter in reversed(self._adapters):
            await adapter.close()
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
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。"""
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
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。"""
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
            try:
                from app.memory import session_checkpoint as _sc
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
        """准备阶段：解析图/状态、恢复挂起、清理上轮瞬态、注入本轮身份。"""
        _app = app if app is not None else self.app
        if _app is None:
            return {"error": "引擎未初始化（start() 未调用）"}
        state = self.sessions.get(thread_id)
        if state is None:
            state = await session_io.restore_session(self, thread_id)
        if sp.get(state, INTERRUPT_KEY):
            if self._approval_timed_out(state):
                waiting = sp.get(state, "_program_child_wait")
                if waiting and "result" not in waiting:
                    await self.resume(waiting["thread_id"], decision="reject", note="父任务审批已超时")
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
        role_prompt = getattr(self, "role_system_prompt", "")
        if role_prompt and not any(m.get("role") == "system" and m.get("content") == role_prompt for m in state.messages):
            state.messages.insert(0, {"role": "system", "content": role_prompt})
        session_io.sanitize_messages(state)
        self._stream_cb_ctx.set(on_token if stream else None)
        self._reasoning_cb_ctx.set(on_reasoning if stream else None)
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        from app.infra.logging_config import set_trace_id as _set_trace_id
        _set_trace_id(thread_id)
        from app.memory.file_snapshot import set_thread_id as _set_snap_thread
        _set_snap_thread(thread_id)
        state.step_count = 0
        state.error = None
        state.done = False
        state.final_output = None
        state.next_node = None
        state.tool_calls = None
        state.parallel_groups = []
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
        sp.set(state, "_replan_count", 0)
        sp.set(state, "_tool_fail_streak", 0)
        sp.set(state, "_verify_attempts", 0)
        sp.pop(state, "_verify_issue", None)
        sp.pop(state, "_verify_exhausted", None)
        sp.pop(state, "verify_warnings", None)
        for _turn_key in _TRANSIENT_SCRATCHPAD_KEYS:
            sp.pop(state, _turn_key, None)
        for _sk in [k for k in state.scratchpad if k.startswith("_sem_hits_")]:
            sp.pop(state, _sk, None)
        if program:
            sp.set(state, "_program_id", program["program_id"])
            if program.get("artifact"):
                sp.set(state, "_program_artifact", program["artifact"])
            sp.set(state, "_program_call_chain", program.get("call_chain", []))
        elif baseline_pid:
            sp.set(state, "_program_id", "loop:" + baseline_pid)
        try:
            from app.memory import session_checkpoint as _sc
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
            await self._prepare_history(state)

            self._apply_run_params(state, mode, program)
            program_result = None if mode in ("ask","inspect") else await self._check_program_routing(
                user_message, thread_id, model, program, baseline_pid
            )
            if program_result is not None:
                return program_result

            self._handle_user_message(state, thread_id, user_message)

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

        _judged = await self._llm_judge_program_reuse(user_message, model=model)
        if _judged and _judged.get("program_id"):
            return await self._exec_program(
                _judged["program_id"],
                thread_id,
                user_message,
                model=model,
                arguments=_judged.get("arguments"),
            )

        return None

    def _handle_user_message(
        self, state: "SynapseState", thread_id: str, user_message: str
    ) -> None:
        """处理用户消息：孤儿收尾 + 追加消息 + 内存上限检查 + 偏好捕获。"""
        session_io.seal_orphan_user(state)
        state.messages.append({"role": "user", "content": user_message})

        try:
            from app.agent_engine.message_manager import enforce_message_cap
            asyncio.create_task(enforce_message_cap(self, state))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[engine] 消息上限检查失败（不影响主流程）: %s", exc)

        if thread_id.startswith("collab-"):
            return
        try:
            from app.memory.store import capture_user_directive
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

        if mode == "ask":
            sp.set(state, "_chat_only", True)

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
        from app.memory import session_checkpoint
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
        from app.infra.logging_config import set_trace_id as _clear_trace_id
        _clear_trace_id("")

    def _active_model(self) -> str:
        """当前轮次使用的模型名（/api/chat 传入覆盖，否则引擎实例默认）。"""
        return self._run_model_ctx.get() or self.model

    def _spawn_bg(self, data: Any) -> "asyncio.Task":
        """治理后的后台任务派发（2026-09-02 审计修复）。"""
        async def _guarded() -> None:
            sem = await _acquire_or_skip()   # 并发满直接返回，不占槽
            if sem is None:
                return
            try:
                awaitable = data() if callable(data) else data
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
                try:
                    await asyncio.wait_for(self._bg_sem.acquire(), timeout=self._bg_timeout)
                    return self._bg_sem
                except Exception:  # noqa: BLE001 - 并发满/超时获取不到 → 跳过
                    self._bg_skipped += 1
                    return None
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
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        from app.infra.logging_config import set_trace_id as _set_trace_id
        _set_trace_id(thread_id)
        from app.memory.file_snapshot import set_thread_id as _set_snap_thread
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
            self._run_model_ctx.set(None)
            self._stream_cb_ctx.set(None)
            self._reasoning_cb_ctx.set(None)
            self._thread_id_ctx.set("")
            from app.infra.logging_config import set_trace_id as _clear_trace_id
            _clear_trace_id(None)

    def _build_graph(self) -> None:
        """向后兼容别名：原 _build_graph 已外置为 app.graph_runtime.build_graph。"""
        return build_graph(self)

    def _load_graph_spec(self) -> dict:
        """加载图拓扑配置（直接推理闭环：entry -> llm_node -> [approval] -> tool_node -> verify_node -> llm_node -> final_node）。"""
        default_spec = {
            "version": 2,
            "entry_default": "llm_node",
            "entry_no_plan": "llm_node",
            "nodes": [
                {"id": "llm_node", "handler": "llm_node", "router": "route_llm", "max_retries": 1},
                {"id": "approval_node", "handler": "approval_node", "router": "route_approval"},
                {"id": "tool_node", "handler": "tool_node", "router": "route_tool"},
                {"id": "verify_node", "handler": "verify_node", "router": "route_verify", "condition": "verification"},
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

