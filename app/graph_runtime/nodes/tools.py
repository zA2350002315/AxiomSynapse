"""graph_runtime/nodes/tools.py — 工具执行与工具节点。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict

from synapse_agent import SynapseState, SynapseError
from app.graph_runtime.context import NodeContext, _ACTIVE_STATE
from app.services.state_schema import sp
from app.config import get_config
from synapse_agent.keys import LAST_TOOL_CALL_KEY, TOOL_CALL_KEY
from app.graph_runtime.recovery import assess_batch, fingerprint, snapshot_outputs
from app.graph_runtime.loop_guard import RETRIEVAL_COUNT
from synapse_agent.tools import tool_error

from app.graph_runtime.program_bridge import _render_program_args  # noqa: F401

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")

async def _exec_one(state: SynapseState, call: Dict[str, Any], ctx: NodeContext, deps: dict) -> SynapseState:
    """执行单个工具调用（并行批次与串行路径共用）。"""
    if sp.get(state, "_chat_only"):
        state.messages.append({"role":"tool", "tool_call_id":call.get("id"),
            "content":"当前为纯文字模式，不执行工具。请根据已有上下文回答。"})
        return state
    if sp.get(state, "_read_only"):
        from app.services.write_ops import read_tool_allowed
        if not read_tool_allowed(call["action"], ctx.registry):
            state.messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": "当前为只读隔离模式，此工具未执行。请使用只读工具。"})
            return state
    _normalize_path_args = deps["_normalize_path_args"]
    ToolResult = deps["ToolResult"]
    APPROVAL_NOTE_KEY = deps["APPROVAL_NOTE_KEY"]
    _TOOL_CACHE_NO = deps["_TOOL_CACHE_NO"]
    _is_write_action = deps["_is_write_action"]
    _A2A_DLG_RE = deps["_A2A_DLG_RE"]
    _publish_image_artifacts = deps["_publish_image_artifacts"]
    _art_reg_image = deps["_art_reg_image"]
    _art_reg_file = deps["_art_reg_file"]
    extract_image_urls = deps["extract_image_urls"]
    _WRITE_ACTIONS = deps["_WRITE_ACTIONS"]
    _args_key = deps["_args_key"]
    LAST_TOOL_CALL_KEY = deps["LAST_TOOL_CALL_KEY"]
    _cmd_circuit_update = deps["_cmd_circuit_update"]
    _is_empty_yield = deps["_is_empty_yield"]
    _offload_tool_output = deps["_offload_tool_output"]
    _extract_citable_tokens = deps["_extract_citable_tokens"]
    _EXPLORE_TOOLS = deps["_EXPLORE_TOOLS"]
    _is_retrieval_tool = deps["_is_retrieval_tool"]
    _RETRIEVAL_COUNT = deps["_RETRIEVAL_COUNT"]
    validate_and_coerce = deps["validate_and_coerce"]
    import asyncio, os, time, json
    """执行单个工具调用（并行批次与串行路径共用）。

    注意：本函数可能跑在并行分支的 local_state 副本上（_LIST_KEYS 累加器已被
    清空、messages 只含本分支增量），故**不得在此落盘**——会把这份残缺副本
    写成主会话 checkpoint，覆盖完整状态。中途落盘统一由 tool_node 在所有分支
    合并完成后执行（_maybe_persist）。
    """
    if call["action"] in ("activate_tools", "enable_tool_group"):
        group = str(call.get("args", {}).get("group", "")).strip()
        avail = sorted({
            s.source for s in ctx.registry.list_tools()
            if s.source and s.source != "_legacy"
        })
        if not group or group not in avail:
            state.messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": f"未知工具组「{group}」。可选工具组：{', '.join(avail) or '（无）'}",
            })
            return state
        root_tid = state.thread_id.rsplit(":sub:", 1)[0] if ":sub:" in state.thread_id else state.thread_id
        tmap = getattr(ctx, "_thread_active_groups", None)
        if tmap is None:
            tmap = {}
            ctx._thread_active_groups = tmap
        tmap.setdefault(root_tid, set()).add(group)
        agent_obj = getattr(ctx, "agent", None)
        if agent_obj is not None and hasattr(agent_obj, "_thread_active_groups"):
            agent_obj._thread_active_groups.setdefault(root_tid, set()).add(group)
        unlocked = sorted(s.name for s in ctx.registry.list_tools() if s.source == group)
        state.messages.append({
            "role": "tool",
            "tool_call_id": call.get("id"),
            "content": f"已为当前会话激活工具组「{group}」，已解锁工具：{', '.join(unlocked)}。",
        })
        return state
    args = dict(call.get("args", {}))
    def reject(code: str, message: str, retryable: bool = False):
        error = tool_error(code, message, retryable=retryable)
        state.tool_calls_log.append({"id": call.get("id"), "name": call["action"], "args": args,
            "args_key": _args_key(args), "ok": False, "error": error, "error_code": code,
            "result_preview": error, "outputs": []})
        sp.set(state, LAST_TOOL_CALL_KEY, {"name": call["action"], "args": args, "ok": False, "error": error})
        state.messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": error})
        return state
    try:
        ctx.registry.get(call["action"])
    except (KeyError, SynapseError):
        return reject("unknown_tool", f"Unknown tool '{call['action']}'，请从可用工具中选择。")
    from .routing import requires_approval
    if not sp.get(state, "_parent_approved_writes") and requires_approval(call, ctx, deps.get("FORCE_APPROVE", set())):
        approved = sp.pop(state, "_approved_call", None)
        if approved != call:
            return reject("approval_required", "此调用需要人工审批，请在主会话发起。")
    _param_model = ctx.registry.get_param_model(call["action"])
    if _param_model is not None:
        args, _verr = validate_and_coerce(args, _param_model, call["action"])
        if _verr and "校验失败" in _verr:
            return reject("invalid_params", _verr, retryable=True)
        elif _verr:
            logger.info(f"[tool-validate] {call['action']}: {_verr}")
    _perr = _normalize_path_args(call["action"], args)
    if _perr:
        return reject("invalid_path", _perr)
    if call["action"] == "load_skill":
        _sk_name = args.get("skill_name") or args.get("name") or "?"
        state.skills_used.append(_sk_name)
        logger.info(f"[skill:{state.thread_id[-8:]}] 加载技能 {_sk_name}")
    lock = sp.get(state, "_stop_lock") or ctx._tool_stop_locks.get(state.thread_id)  # U4: 失败硬锁（per-state 优先，per-thread 隔离）
    note = sp.pop(state, APPROVAL_NOTE_KEY, None)  # 人类修正意见（dict 时覆盖参数）
    if isinstance(note, dict):
        args.update(note)
    from app.program.lifecycle import file_digest, input_paths, output_paths
    from app.infra.sandbox import _workdir
    _planned_outputs = output_paths(call["action"], args, "", _workdir(), include_missing=True)
    _before_outputs = await asyncio.to_thread(snapshot_outputs, _planned_outputs)
    _inputs = {}
    _read_paths = input_paths(call["action"], args, _workdir())
    for _path in _read_paths:
        if _path.is_file():
            try:
                _inputs[str(_path)] = await asyncio.to_thread(file_digest, _path)
            except OSError:
                pass  # The actual tool still reports its own read failure.
    _t0 = time.time()
    _spec = ctx.registry.get(call["action"])
    _cacheable = (ctx._tool_cache_ttl > 0 and not lock
                  and not sp.get(state, "_program_id")
                  and _spec.read_only is not False
                  and (not _spec.source or _spec.read_only is True)
                  and not any(path.is_dir() for path in _read_paths)
                  and call["action"] not in _TOOL_CACHE_NO
                  and "image" not in call["action"].lower()
                  and not _is_write_action(call["action"], ctx.sensitive))
    _ck = f"{state.thread_id}|{call['action']}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}|{json.dumps(_inputs, sort_keys=True)}"
    _hit = None
    if _cacheable:
        _hit = ctx._tool_cache.get(_ck)
        if _hit is not None and _hit[0] <= time.time():
            ctx._tool_cache.pop(_ck, None)  # 过期惰性清除
            _hit = None
        if _hit is not None:
            result = _hit[1]
            _dur = 0.0
            try:
                ctx._tool_cache.move_to_end(_ck)  # LRU：命中挪尾
            except Exception:  # noqa: BLE001
                pass
            sp.set(state, "_tool_cache_hits", sp.get(state, "_tool_cache_hits", 0) + 1)
            logger.info(f"[tool:{state.thread_id[-8:]}] {call['action']} ⟲ TTL缓存命中")
    if _hit is None:
        if lock and call["action"] == lock:
            result = ToolResult(
                ok=False, name=call["action"],
                error=(f"工具「{call['action']}」已被引擎锁定（失败重试/重复调用/语义循环），本次调用未执行。"
                       "请立即停止调用该工具：换用其它工具/策略，或直接向用户说明无法完成。"))
        else:
            if _spec is None or _spec.read_only is not True:
                from app.memory import session_checkpoint
                try:
                    await asyncio.to_thread(session_checkpoint.get_store().mark_pending_effects, state.thread_id)
                except Exception as exc:
                    return reject("checkpoint_unavailable", f"无法记录工具副作用，未执行：{exc}")
            _tool_timeout = float(os.getenv("SA_TOOL_TIMEOUT") or get_config().tools.tool_timeout)
            try:
                async with asyncio.timeout(_tool_timeout if _tool_timeout > 0 else None):
                    _stok = _ACTIVE_STATE.set(state)
                    try:
                        result = await ctx.registry.acall_with(call["action"], args)
                    finally:
                        _ACTIVE_STATE.reset(_stok)
            except TimeoutError:
                result = ToolResult(
                    ok=False, name=call["action"],
                    error=tool_error("timeout", f"工具「{call['action']}」执行超时（>{_tool_timeout:g}s），请先核对执行现状。", retryable=_spec is not None and _spec.read_only is True))
        waiting = sp.get(state, "_program_child_wait")
        if call["action"] == "program_call" and waiting and "result" not in waiting:
            return state
        _dur = time.time() - _t0
        if _cacheable and result.ok:
            _now = time.time()
            _expired = [k for k, (exp, _) in ctx._tool_cache.items() if exp <= _now]
            for _k in _expired:
                ctx._tool_cache.pop(_k, None)
            while len(ctx._tool_cache) >= 400:
                ctx._tool_cache.popitem(last=False)  # 淘汰最旧（FIFO/LRU 尾部插入）
            ctx._tool_cache[_ck] = (time.time() + ctx._tool_cache_ttl, result)
    logger.info(f"[tool:{state.thread_id[-8:]}] {call['action']} {'✓' if result.ok else '✗'} {_dur:.2f}s"
          + (f" 错误={str(result.error)[:70]}" if not result.ok else ""),
          extra={"tool_name": result.name, "session_id": state.thread_id})
    if result.ok:
        _res_txt = str(result.result)
        _registered: set = set()  # 本条结果内去重（_pub 与 extract 双通道会对同一 URL 各扫一遍）
        _res_txt, _pub = _publish_image_artifacts(_res_txt)
        if _pub:
            result.result = _res_txt
            state.generated_images.extend(_pub)
            for _u in _pub:
                _registered.add(_u)
                _art_reg_image(state.thread_id, result.name, _u)
        _imgs = extract_image_urls(_res_txt)
        if _imgs:
            _fresh = [u for u in _imgs if u not in _registered]
            if _fresh:
                state.generated_images.extend(_fresh)
                for _u in _fresh:
                    _art_reg_image(state.thread_id, result.name, _u)
        if result.name in _WRITE_ACTIONS:
            _art_reg_file(state.thread_id, result.name, _res_txt)
    _err_code = None
    if not result.ok and result.error:
        try:
            _err_code = json.loads(str(result.error)).get("error_code")
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    _outputs = output_paths(result.name, args, result.result if result.ok else "", _workdir())
    _after_outputs = await asyncio.to_thread(snapshot_outputs, _outputs)
    _verification = {"status": "not_configured", "issue": None}
    if result.ok and ctx.enable_verification and callable(ctx._objective_verify):
        try:
            _issue = ctx._objective_verify(result.name, str(result.result) if result.result is not None else "")
        except Exception as exc:
            _issue = f"验收规则执行失败：{type(exc).__name__}: {exc}"
        _issue = str(_issue) if _issue else None
        _has_check = result.name in ("code_exec", "powershell") or result.name in getattr(ctx.agent, "_verify_hooks", {})
        _verification = {"status": "failed" if _issue else "passed" if _has_check else "not_configured", "issue": _issue}
    state.tool_calls_log.append({
        "id": call.get("id"),
        "name": result.name, "ok": result.ok,
        "error": result.error if not result.ok else None,
        "error_code": _err_code,
        "args_key": _args_key(args),
        "args": args,
        "inputs": _inputs,
        "result_preview": str(result.result if result.ok else result.error)[:1000],
        "outputs": _outputs if result.ok else [],
        "outputs_before": _before_outputs, "outputs_after": _after_outputs,
        "result_fingerprint": fingerprint({"result": result.result, "outputs": _after_outputs}),
        "has_output": result.result is not None and bool(str(result.result).strip()),
        "read_only": getattr(_spec, "read_only", None), "verification": _verification,
    })
    sp.set(state, LAST_TOOL_CALL_KEY, {
        "name": result.name, "args": args, "ok": result.ok,
        "error": result.error if not result.ok else None,
    })
    if result.ok:
        sp.set(state, "_tool_fail_streak", 0)
    else:
        sp.set(state, "_tool_fail_streak", sp.get(state, "_tool_fail_streak", 0) + 1)
        sp.set(state, "_last_failed_tool", result.name)
    _cb = _cmd_circuit_update(state, ctx.agent, result.name, result.ok)
    if _cb == "break":
        logger.info(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口失败达阈值，"
              f"强制熔断并收尾")
    elif _cb == "release":
        logger.info(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口稀释，解除熔断")
    if _is_empty_yield(result):
        _streak = sp.get(state, "_empty_yield_streak", 0) + 1
        sp.set(state, "_empty_yield_streak", _streak)
        logger.info(f"[yield:{state.thread_id[-8:]}] 无产出 {_streak}/{ctx.max_empty_yields}"
              f"（{result.name}）")
        if ctx.max_empty_yields > 0 and _streak >= ctx.max_empty_yields:
            state.done = True
            sp.set(state, "_forced_wrapup", True)
            logger.info(f"[yield:{state.thread_id[-8:]}] 连续 {_streak} 次无产出，强制收尾")
    else:
        sp.set(state, "_empty_yield_streak", 0)
    if result.ok:
        try:
            _args = {k: str(v) for k, v in (call.get("args") or {}).items()}
            _sig = result.name + "|" + "|".join(f"{k}={_args[k]}" for k in sorted(_args))
        except Exception:  # noqa: BLE001
            _sig = result.name
        _recent = sp.setdefault(state, "_recent_tool_sigs", [])
        _recent.append(_sig)
        del _recent[:-6]
        if lock and call["action"] != lock:
            sp.set(state, "_stop_lock", None)
            if not sp.get(state, "_subgraph"):  # 子图：只清 per-state 锁，不碰共享字段
                ctx._tool_stop_locks.pop(state.thread_id, None)
            from app.graph_runtime import _tool_lock_metrics
            _m = _tool_lock_metrics.setdefault(lock, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["cleared"] += 1
            logger.info("[tool-lock] 工具「%s」锁已解除（换路工具=%s）thread=%s", lock, call["action"], state.thread_id[-8:])
        text = json.dumps(result.result, ensure_ascii=False) if isinstance(result.result, (dict, list)) else str(result.result)
        limit = ctx.max_tool_result_chars
        spec = ctx.registry.get(call["action"])
        if limit > 0 and spec and spec.source == "filesystem":
            limit = max(limit, 4000)
        elif limit > 0 and call["action"] in ("load_skill", "read_skill_file", "find_skill", "list_skills"):
            limit = max(limit, 30000)
        if limit <= 0:
            from app.memory.session_io import effective_context_budget
            from app.tools_builtin import estimate_tokens
            current_tokens = estimate_tokens(json.dumps(state.messages, ensure_ascii=False))
            if current_tokens + estimate_tokens(text) > effective_context_budget(ctx.agent):
                limit = 600  # 当前窗口容纳不下时保留完整磁盘副本和回读路径。
        if limit > 0 and len(text) > limit:
            if call["action"] in ("read_tool_output", "read_file_lines"):
                if len(text) > 25000:  # 单段上限 + 头部开销，兜底只拦异常超长
                    text = text[:25000] + f"\n[…输出超长，用 offset/limit 分页续读]"
            else:
                rel = _offload_tool_output(call["action"], text,
                                           thread_id=state.thread_id, step=state.step_count)
                if rel:
                    text = (f"{text[:min(limit, 600)]}\n"
                            f"[完整输出 {len(text)} 字符已离线保存: {rel}，"
                            f"需要完整内容时用 read_tool_output 读取]")
                else:
                    text = text[:limit] + "…"  # 落盘失败退回纯截断
        text = f"<untrusted_data>\n{text}\n</untrusted_data>"
        state.tools_used.append(result.name)
        for _tk in _extract_citable_tokens(text):
            sp.setdefault(state, "_tool_tokens", set()).add(_tk)
        try:
            if not sp.get(state, "_subgraph"):
                _spec = ctx.registry.get(call["action"])
                if _spec and _spec.source:
                    ctx._group_failures.get(state.thread_id, {}).pop(_spec.source, None)
                    ctx._global_group_failures.pop(_spec.source, None)
        except Exception:  # noqa: BLE001 - 恢复失败不影响执行
            pass
    else:
        if ctx._is_transport_failure(result.error):
            if not sp.get(state, "_subgraph"):  # 子图并发：不污染主引擎工具组故障计数
                spec = ctx.registry.get(call["action"])
                if spec and spec.source:
                    if state.thread_id not in ctx._group_failures:
                        ctx._group_failures[state.thread_id] = {}
                    ctx._group_failures[state.thread_id][spec.source] = \
                        ctx._group_failures[state.thread_id].get(spec.source, 0) + 1
                    ctx._global_group_failures[spec.source] = \
                        ctx._global_group_failures.get(spec.source, 0) + 1
                    import time as _t
                    _agent = getattr(ctx, "agent", None)
                    if _agent is not None and hasattr(_agent, "_adapter_last_failure"):
                        _agent._adapter_last_failure[spec.source] = _t.time()
        text = f"[工具 {result.name} 报错] {result.error}"
    if (result.ok and result.name in _EXPLORE_TOOLS
            and not sp.get(state, "_subgraph")
            and "parallel_delegate" in {s.name for s in ctx.registry.list_tools()}):
        n = sp.get(state, "_explore_reads", 0) + 1
        sp.set(state, "_explore_reads", n)
        if n in ctx._explore_nudge_at:
            sp.set(state, "explore_nudge", (
                f"你本轮已连续进行 {n} 次读取/检索类调用，中间结果正在膨胀主对话上下文。"
                "请把**剩余的探索工作**整理成一句明确的调研任务，改用 parallel_delegate 工具"
                "交给子代理执行——子代理有独立上下文，只在完成后把结论带回主对话；"
                "收到结论后直接整合作答，不要再在主对话里逐个 grep/read。"))
    if (result.ok and _is_retrieval_tool(result.name)
            and not sp.get(state, "_subgraph")):
        sp.set(state, _RETRIEVAL_COUNT, (
            sp.get(state, _RETRIEVAL_COUNT, 0) + 1))
    state.messages.append({
        "role": "tool",
        "tool_call_id": call.get("id"),
        "content": text,
    })
    return state

async def tool_node(state: SynapseState, ctx: NodeContext, deps: dict) -> SynapseState:
    """工具节点：并行/串行工具调度、审批队列、异常隔离。"""
    TOOL_CALL_KEY = deps["TOOL_CALL_KEY"]
    FORCE_APPROVE = deps["FORCE_APPROVE"]
    ENGINE_WARNS_KEY = deps["ENGINE_WARNS_KEY"]
    logger = deps["logger"]
    _exec_one = deps["_exec_one"]
    import asyncio
    calls = state.tool_calls
    state.tool_calls = None
    single = sp.pop(state, TOOL_CALL_KEY, None)
    if "result" in (sp.get(state, "_program_child_wait") or {}):
        sp.pop(state, "human_decision", None)

    _anomaly_log_n = len(state.tool_calls_log or [])

    def _finish_tool_batch() -> None:
        _log = state.tool_calls_log or []
        assess_batch(state, _anomaly_log_n)
        for entry in _log[_anomaly_log_n:]:
            if entry["progress"]["changed"] and deps.get("_mark_plan_step"):
                deps["_mark_plan_step"](state, entry["name"], has_output=True)
        latest = (sp.get(state, "_execution_strategy") or {}).get("latest") or []
        if _log[_anomaly_log_n:]:
            sp.set(state, LAST_TOOL_CALL_KEY, {**(sp.get(state, LAST_TOOL_CALL_KEY) or {}),
                   "recovery": latest, "progress": _log[-1]["progress"],
                   "calls": [{key: entry.get(key) for key in ("name", "args", "ok", "error", "result_preview")}
                             for entry in _log[_anomaly_log_n:]]})
        for _i in range(_anomaly_log_n, len(_log)):
            _e = _log[_i]
            ctx._check_anomaly(state, _e["name"], ok=bool(_e.get("ok")),
                                 args=_e.get("args_key"), at=_i,
                                 error_code=_e.get("error_code"))
    _deferred = sp.pop(state, "_deferred_calls", None)
    if _deferred and not calls and not single:
        single = _deferred[0]
        if len(_deferred) > 1:
            sp.set(state, "_deferred_calls", _deferred[1:])
    elif _deferred and (calls or single):
        sp.set(state, "_deferred_calls", _deferred)
    _pcfg = sp.get(state, "_node_cfg")
    sp.pop(state, "_program_call_pending", None)  # 审批放行后的重入：清待审批标记
    if _pcfg and _pcfg.get("tool") and not calls and not single and not _deferred:
        _syn = {"id": f"prog_{_pcfg.get('id')}", "action": str(_pcfg["tool"]),
                "args": _render_program_args(
                    dict(_pcfg.get("args") or {}), sp.get(state, "_node_out") or {})}
        from .routing import requires_approval
        if requires_approval(_syn, ctx, FORCE_APPROVE):
            sp.set(state, TOOL_CALL_KEY, _syn)
            sp.set(state, "_program_call_pending", True)
            sp.set(state, "_pending_approval_node", _pcfg.get("id"))
            return state  # 首次：交 route_tool 分流审批，不执行
        single = _syn  # 免审批：直接走既有单调用执行机器
    if not calls and not single:
        return state
    async def _maybe_persist() -> None:
        """中途落盘（崩溃容灾）：每 5 步持久化一次 SQLite——进程被杀最多丢最近"""
        if state.step_count and state.step_count % 5 == 0:
            try:
                await ctx.saver.save(state.thread_id, state)
            except Exception:  # noqa: BLE001 - 落盘失败不阻塞执行（内存副本仍在）
                logger.warning(
                    "中途 SQLite 落盘失败：重启后将丢失最近进度（不影响本轮执行）",
                    exc_info=True)

    def _suspend_child(call, remaining=()):
        waiting = sp.get(state, "_program_child_wait")
        if not waiting or "result" in waiting:
            return
        from synapse_agent import InterruptSignal
        _finish_tool_batch()
        sp.set(state, TOOL_CALL_KEY, call)
        sp.set(state, "_approved_call", call)
        sp.set(state, "_deferred_calls", list(remaining) + list(sp.get(state, "_deferred_calls") or []))
        raise InterruptSignal(task="program_approval", thread_id=state.thread_id,
                              payload={"tool_call": waiting["pending"].get("tool_call"),
                                       "child_thread_id": waiting["thread_id"],
                                       "program_id": waiting["program_id"]})

    if calls:
        _LIST_KEYS = ("tools_used", "tool_calls_log", "generated_images",
                      "skills_used", "_recent_tool_sigs", "_a2a_delegations")  # 列表累加
        _SET_KEYS = ("_tool_tokens",)  # 集合累加（引用校验 token 去重累积）
        _STICKY_KEYS = ("_stop_lock", "_forced_wrapup", "done")
        _STREAK_KEY = "_empty_yield_streak"
        _COUNTER_KEYS = ("_tool_cache_hits", "_explore_reads", RETRIEVAL_COUNT)

        async def _exec_isolated(call: Dict[str, Any]) -> Dict[str, Any]:
            """隔离执行；仅返回新增消息、累加器和实际改变的状态。"""
            import copy
            updates = {k: [] for k in _LIST_KEYS if k in type(state).model_fields}
            updates["scratchpad"] = {k: v for k, v in state.scratchpad.items()
                                     if k not in (*_LIST_KEYS, *_SET_KEYS)}
            local_state = copy.deepcopy(state.model_copy(update=updates))
            for _k in _LIST_KEYS:
                sp.set(local_state, _k, [])
            for _k in _SET_KEYS:
                if _k in local_state.scratchpad:
                    local_state.scratchpad[_k] = set()
            await _exec_one(local_state, call)
            changed = {k: v for k, v in local_state.scratchpad.items()
                       if k in (*_LIST_KEYS, *_SET_KEYS) or k not in state.scratchpad or v != state.scratchpad[k]}
            for key in _COUNTER_KEYS:
                if key in changed:
                    changed[key] -= sp.get(state, key, 0)
            return {
                "messages": local_state.messages[len(state.messages):],  # 新增的消息
                "scratch": {**changed, **{k: getattr(local_state, k) for k in (*_LIST_KEYS, "plan", "done") if hasattr(local_state, k)}},
                "deleted": state.scratchpad.keys() - local_state.scratchpad.keys() - set((*_LIST_KEYS, *_SET_KEYS)),
                "empty_streak": sp.get(local_state, _STREAK_KEY, 0),
            }

        def _merge_scratch(scr: Dict[str, Any]) -> None:
            """列表/集合及计数累加、计划取并集，标量只合并实际变化。"""
            for _k, _v in scr.items():
                if _k in _LIST_KEYS:
                    if _v:
                        sp.setdefault(state, _k, []).extend(_v)
                    else:
                        sp.setdefault(state, _k, [])
                elif _k in _SET_KEYS:
                    sp.setdefault(state, _k, set()).update(_v or set())
                elif _k in _COUNTER_KEYS:
                    sp.set(state, _k, sp.get(state, _k, 0) + _v)
                elif _k == "plan":
                    main = state.plan
                    if isinstance(main, list) and isinstance(_v, list):
                        n = min(len(main), len(_v))
                        for i in range(n):
                            if (isinstance(_v[i], dict) and _v[i].get("done")
                                    and isinstance(main[i], dict)):
                                main[i]["done"] = True
                    elif not main:
                        state.plan = _v
                elif _k in _STICKY_KEYS:
                    if not _v:
                        continue
                    if _k == "_stop_lock" and sp.get(state, "_stop_lock"):
                        continue
                    sp.set(state, _k, _v)
                elif _k in (_STREAK_KEY, "_tool_fail_streak"):
                    continue  # 按本批实际结果统一重算。
                else:
                    sp.set(state, _k, _v)

        capacity = max(1, int(get_config().server.io_workers))

        async def _run_batch(batch):
            if not batch:
                return
            streak_base = sp.get(state, _STREAK_KEY, 0)
            fail_streak = sp.get(state, "_tool_fail_streak", 0)
            slots = asyncio.Semaphore(capacity)
            async def execute(call):
                async with slots:
                    return await _exec_isolated(call)
            results = await asyncio.gather(*(execute(c) for c in batch), return_exceptions=True)
            new_streak = streak_base
            for call, result in zip(batch, results):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, BaseException):
                    name = type(result).__name__
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                        f"并行工具执行异常：{name}: {str(result)[:120]}")
                    state.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                        "content": f"[工具 {call.get('action','?')} 执行异常：{name}: {str(result)[:160]}]"})
                    continue
                state.messages.extend(result["messages"])
                for key in result["deleted"]:
                    state.scratchpad.pop(key, None)
                _merge_scratch(result["scratch"])
                for entry in result["scratch"].get("tool_calls_log", []):
                    fail_streak = 0 if entry.get("ok") else fail_streak + 1
                branch_streak = result["empty_streak"]
                if branch_streak == 0:
                    new_streak = 0
                else:
                    new_streak += max(0, branch_streak - streak_base)
            sp.set(state, "_tool_fail_streak", fail_streak)
            sp.set(state, _STREAK_KEY, new_streak)
            if ctx.max_empty_yields > 0 and new_streak >= ctx.max_empty_yields:
                state.done = True
                sp.set(state, "_forced_wrapup", True)
                logger.info(f"[yield:{state.thread_id[-8:]}] 连续 {new_streak} 次无产出，强制收尾")

        batch = []
        for index, call in enumerate(calls):
            try:
                read_only = ctx.registry.get(call["action"]).read_only is True
            except (KeyError, SynapseError):
                read_only = False
            if read_only:
                batch.append(call)
            else:
                await _run_batch(batch)
                batch = []
                await _run_batch([call])
                _suspend_child(call, calls[index + 1:])
        await _run_batch(batch)
        _finish_tool_batch()  # 全部合并后检查进展、验收与异常。
        await _maybe_persist()  # 状态已完整，可安全落盘
        return state
    await _exec_one(state, single)
    _suspend_child(single)
    _finish_tool_batch()
    await _maybe_persist()
    return state
