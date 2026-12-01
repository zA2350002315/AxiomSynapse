"""graph_runtime/nodes/tools.py — 工具执行与工具节点。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict

from synapse_agent import SynapseState, SynapseError
from app.graph_runtime.context import NodeContext, _ACTIVE_STATE
from app.state_schema import sp
from app.config import get_config
from synapse_agent.keys import LAST_TOOL_CALL_KEY, TOOL_CALL_KEY
from app.graph_runtime.recovery import assess_batch, fingerprint, snapshot_outputs
from app.graph_runtime.loop_guard import RETRIEVAL_COUNT
from synapse_agent.tools import tool_error

from .planner import _render_program_args  # noqa: F401  (re-exported for tool_node)

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")


async def _exec_one(state: SynapseState, call: Dict[str, Any], ctx: NodeContext, deps: dict) -> SynapseState:
    """执行单个工具调用（并行批次与串行路径共用）。"""
    if sp.get(state, "_chat_only"):
        state.messages.append({"role":"tool", "tool_call_id":call.get("id"),
            "content":"当前为纯文字模式，不执行工具。请根据已有上下文回答。"})
        return state
    from app.durable_execution.runtime import task_runtime,read_tool_allowed
    _read_meter=task_runtime.get()
    if _read_meter and _read_meter.read_only and not read_tool_allowed(call["action"],ctx.registry):
        state.messages.append({"role":"tool","tool_call_id":call.get("id"),"content":"当前为只读检查阶段，此工具未执行。请使用只读文件工具，不执行命令或写入。"})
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
    # 元工具：激活工具组（动态加载——下一轮 llm 请求自动注入该组 Schema）
    if call["action"] == "enable_tool_group":
        group = str(call.get("args", {}).get("group", ""))
        ctx.active_groups = (ctx.active_groups or set()) | {group}
        state.messages.append({
            "role": "tool",
            "tool_call_id": call.get("id"),
            "content": f"已激活工具组「{group}」，现在可以直接调用该组的工具了。",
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
    # 2026-09-22 安全止血：RBAC 权限检查——restricted 角色的 API Key 禁止调用危险工具。
    # 执行身份由入口绑定；委派任务继承上下文，远程未知身份不获得管理员权限。
    from app.security.context import execution_role
    _api_key_role = sp.get(state, "_api_key_role", execution_role.get())
    if _api_key_role != "admin":
        from app.security.api_keys import DANGEROUS_TOOLS
        spec = ctx.registry.get(call["action"])
        if (call["action"] in DANGEROUS_TOOLS or _is_write_action(call["action"], ctx.sensitive)
                or call["action"] in ctx.sensitive or (spec and spec.source and spec.read_only is not True)):
            logger.warning("[rbac-denied:%s] restricted API Key 尝试调用危险工具「%s」，已拒绝",
                           state.thread_id[-8:], call["action"])
            return reject("permission_denied", f"权限不足：restricted 角色禁止调用危险工具（{call['action']}），需要管理员权限。")
    from .routing import requires_approval
    if requires_approval(call, ctx, deps.get("FORCE_APPROVE", {"a2a_delegate"})):
        approved = sp.pop(state, "_approved_call", None)
        if approved != call:
            return reject("approval_required", "此调用需要人工审批，请在主会话发起。")
    # 结构化输出强校验：按工具 pydantic schema 校验参数，常见类型错误自动修复，
    # 无法修复时返回明确错误（带期望 schema），引导模型下一轮修正。
    _param_model = ctx.registry.get_param_model(call["action"])
    if _param_model is not None:
        args, _verr = validate_and_coerce(args, _param_model, call["action"])
        if _verr and "校验失败" in _verr:
            # 修复：校验失败必须像正常失败路径一样回填 role=tool 消息，否则提前 return
            # 会跳过末尾 append、隔离执行又忽略返回值，错误被吞、LLM 无法自愈
            return reject("invalid_params", _verr, retryable=True)
        elif _verr:
            logger.info(f"[tool-validate] {call['action']}: {_verr}")
    # 工具边界路径契约：归一化 + 输入类工具的存在性前置检查（错误可行动）
    _perr = _normalize_path_args(call["action"], args)
    if _perr:
        return reject("invalid_path", _perr)
    # 机制徽标：load_skill 命中时记录技能名（前端回合 meta 展示技能使用）
    if call["action"] == "load_skill":
        _sk_name = args.get("skill_name") or args.get("name") or "?"
        state.skills_used.append(_sk_name)
        logger.info(f"[skill:{state.thread_id[-8:]}] 加载技能 {_sk_name}")
    lock = sp.get(state, "_stop_lock") or ctx._tool_stop_locks.get(state.thread_id)  # U4: 失败硬锁（per-state 优先，per-thread 隔离）
    note = sp.pop(state, APPROVAL_NOTE_KEY, None)  # 人类修正意见（dict 时覆盖参数）
    if isinstance(note, dict):
        args.update(note)
    from app.program.lifecycle import file_digest, input_paths, output_paths
    from app.sandbox import _workdir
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
    # 失败止损硬锁：同工具连续失败 ≥3 次后被引擎锁定，后续调用直接拒绝执行（不再让模型反复猜）
    _t0 = time.time()
    # 工具结果短 TTL 缓存（机制层）：同工具+同参数的只读调用在 TTL 内直接回缓存，
    # 砍掉"分页回读同一段/重复检索"类空转轮。只缓存成功且非写类/非执行类/非委派类/
    # 非生图类结果；SA_TOOL_CACHE_TTL=0 关闭。
    # 目录工具可能递归读取，文件指纹不足以判断这类缓存是否仍然有效。
    _spec = ctx.registry.get(call["action"])
    _cacheable = (ctx._tool_cache_ttl > 0 and not lock
                  and not sp.get(state, "_program_id")
                  and _spec.read_only is not False
                  and (not _spec.source or _spec.read_only is True)
                  and not any(path.is_dir() for path in _read_paths)
                  and call["action"] not in _TOOL_CACHE_NO
                  and "image" not in call["action"].lower()
                  and not _is_write_action(call["action"], ctx.sensitive))
    # 键含 thread_id（2026-09-11）：ctx._tool_cache 实为 agent 级共享（build_graph
    # 每 agent 一次，缓存跨所有会话存活），无 thread 维度会把 A 会话的只读结果
    # 喂给 B 会话中同参的会话相关工具（如 memory_recall 类）。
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
            from app.durable_execution.runtime import task_runtime
            _meter = task_runtime.get()
            if _meter and _meter.claim("tools"):
                return reject("task_budget", "任务执行预算已用完，本次工具未执行。请调整预算后继续。")
            if _spec is None or _spec.read_only is not True:
                from app import session_checkpoint
                try:
                    await asyncio.to_thread(session_checkpoint.get_store().mark_pending_effects, state.thread_id)
                except Exception as exc:
                    return reject("checkpoint_unavailable", f"无法记录工具副作用，未执行：{exc}")
            # 工具调用级超时护栏（2026-09-02 修复）：某工具（网络/子代理/阻塞后端）挂起时
            # 不再拖死整条图主循环；超时返回可读错误，交由引擎既有失败自愈/重规划路径兜底。
            # 使用 asyncio.timeout（定时器护栏，不额外 create_task，保持轻量）。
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
        # Prometheus 工具调用指标埋点（无副作用）
        try:
            from app.metrics import record_tool_call
            record_tool_call(call["action"], "success" if result.ok else "error", _dur)
        except Exception:  # noqa: BLE001
            pass
        if _cacheable and result.ok:
            # LRU 容量护栏（2026-09-02 审计修复）：先清已过期项，仍超限则淘汰最旧
            # ——不再"满 400 一把梭 clear"（命中率脉冲式归零）
            _now = time.time()
            _expired = [k for k, (exp, _) in ctx._tool_cache.items() if exp <= _now]
            for _k in _expired:
                ctx._tool_cache.pop(_k, None)
            while len(ctx._tool_cache) >= 400:
                ctx._tool_cache.popitem(last=False)  # 淘汰最旧（FIFO/LRU 尾部插入）
            ctx._tool_cache[_ck] = (time.time() + ctx._tool_cache_ttl, result)
    # ---- A2A 委派转录提取（让远程 Agent 协作对话在 UI 内联可见） ----
    # delegate_and_record 把转录 id 埋进工具结果字符串；在此剥离标记、回读共享
    # 存储、挂到 scratchpad['_a2a_delegations']，最终经 SSE done 透出前端。
    if result.ok and result.result and isinstance(result.result, str):
        _m = _A2A_DLG_RE.search(result.result)
        if _m:
            try:
                from app.a2a_delegations_store import read_delegation
                _dlg = read_delegation(_m.group(1))
                if _dlg:
                    sp.setdefault(state, "_a2a_delegations", []).append(_dlg)
            except Exception:  # noqa: BLE001 - 取转录失败不影响主流程
                _dlg = None
            # 就地剥离标记，避免标记残留在工具消息里糊给模型
            result.result = _A2A_DLG_RE.sub("", result.result).strip()
    logger.info(f"[tool:{state.thread_id[-8:]}] {call['action']} {'✓' if result.ok else '✗'} {_dur:.2f}s"
          + (f" 错误={str(result.error)[:70]}" if not result.ok else ""),
          extra={"tool_name": result.name, "session_id": state.thread_id})
    # 收集工具结果里落盘的图片 URL（/generated/...）→ 消息 images 字段，前端直接渲染画廊
    if result.ok:
        _res_txt = str(result.result)
        # 产物发布契约：本地图片路径/file:// → 同源 /generated/ URL（原位改写，
        # 模型下一轮看到的就是可用 URL，不再往回复里抄 file://）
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
        # 产物登记：落盘文件（write_file/code_exec 等）
        if result.name in _WRITE_ACTIONS:
            _art_reg_file(state.thread_id, result.name, _res_txt)
    # 评测指标：逐次工具调用明细（成功/失败 + 错误），供 eval 统计「工具调用成功率」
    # 提取 error_code（参数校验错误不算工具失败，不触发硬锁）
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
    # U1: 维护会话级连续失败计数，供 route_tool 决定是否改走 planner 重规划
    if result.ok:
        sp.set(state, "_tool_fail_streak", 0)
    else:
        sp.set(state, "_tool_fail_streak", sp.get(state, "_tool_fail_streak", 0) + 1)
        sp.set(state, "_last_failed_tool", result.name)
    # 命令类工具滑动窗口失败熔断（2026-09-04 新增）：成功/失败都入队，不被零星成功骗过。
    # 达阈值→熔断+收尾；窗口稀释→解锁。详参模块底部 _cmd_circuit_update。
    _cb = _cmd_circuit_update(state, ctx.agent, result.name, result.ok)
    if _cb == "break":
        logger.info(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口失败达阈值，"
              f"强制熔断并收尾")
    elif _cb == "release":
        logger.info(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口稀释，解除熔断")
    # 空产出计数（2026-09-04）：失败/超时/空返回统一计为"无产出"，连续达阈值
    # 即强制收尾——模型依据可见的失败历史如实总结，引擎**不注入任何文字提醒**
    # （教训/纠偏类注入已于 09-03 全砍，此处只做客观计数与行为约束）。
    if _is_empty_yield(result):
        _streak = sp.get(state, "_empty_yield_streak", 0) + 1
        sp.set(state, "_empty_yield_streak", _streak)
        logger.info(f"[yield:{state.thread_id[-8:]}] 无产出 {_streak}/{ctx.max_empty_yields}"
              f"（{result.name}）")
        if ctx.max_empty_yields > 0 and _streak >= ctx.max_empty_yields:
            # 强制收尾：不再让模型继续换方法试错（历史里已有 N 次失败证据）
            state.done = True
            sp.set(state, "_forced_wrapup", True)
            logger.info(f"[yield:{state.thread_id[-8:]}] 连续 {_streak} 次无产出，强制收尾")
    else:
        sp.set(state, "_empty_yield_streak", 0)
    if result.ok:
        # ① 重复调用检测（步数浪费治理）：记录调用签名（工具名 + 规范化参数），
        # llm_node 据此识别"同工具同参数连打"的死循环并强制改道。TTL 缓存已经
        # 让重复调用不花 token，但**仍然烧步数**——步数是长任务最紧的资源。
        try:
            _args = {k: str(v) for k, v in (call.get("args") or {}).items()}
            _sig = result.name + "|" + "|".join(f"{k}={_args[k]}" for k in sorted(_args))
        except Exception:  # noqa: BLE001
            _sig = result.name
        _recent = sp.setdefault(state, "_recent_tool_sigs", [])
        _recent.append(_sig)
        del _recent[:-6]
        # 换路成功（非锁定工具调用成功）→ 解除失败止损锁
        if lock and call["action"] != lock:
            sp.set(state, "_stop_lock", None)
            if not sp.get(state, "_subgraph"):  # 子图：只清 per-state 锁，不碰共享字段
                ctx._tool_stop_locks.pop(state.thread_id, None)
            # 锁清除度量：记录哪个工具的锁被解除、由哪个工具换路触发
            from app.graph_runtime import _tool_lock_metrics
            _m = _tool_lock_metrics.setdefault(lock, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["cleared"] += 1
            logger.info("[tool-lock] 工具「%s」锁已解除（换路工具=%s）thread=%s", lock, call["action"], state.thread_id[-8:])
        text = json.dumps(result.result, ensure_ascii=False) if isinstance(result.result, (dict, list)) else str(result.result)
        # 大结果工具放大截断：filesystem 来源（目录/文件列表天然大）放宽到至少 4000，
        # 避免反复分批读取烧 token；按 source 匹配——该来源新增工具自动生效。
        # （注意是 max(limit, 4000) 放大而非封顶：默认 max_tool_result_chars=16000
        #  时此分支不生效，仅当某实例把阈值调小到 4000 以下时兜底。）
        limit = ctx.max_tool_result_chars
        spec = ctx.registry.get(call["action"])
        if limit > 0 and spec and spec.source == "filesystem":
            limit = max(limit, 4000)
        elif limit > 0 and call["action"] in ("load_skill", "read_skill_file", "find_skill", "list_skills"):
            # 技能内容（L1/L2）应完整注入上下文：对齐 Anthropic Agent Skills 标准，
            # SKILL.md 正文与 references 模板是流程指令，不应被默认截断阈值离线化
            # （否则弱模型不会 read_tool_output 取回而卡死）。放宽到至少 30000。
            limit = max(limit, 30000)
        if limit <= 0:
            from app.session_io import effective_context_budget
            from app.tools_builtin import estimate_tokens
            current_tokens = estimate_tokens(json.dumps(state.messages, ensure_ascii=False))
            if current_tokens + estimate_tokens(text) > effective_context_budget(ctx.agent):
                limit = 600  # 当前窗口容纳不下时保留完整磁盘副本和回读路径。
        if limit > 0 and len(text) > limit:
            if call["action"] in ("read_tool_output", "read_file_lines"):
                # 豁免离线化（防 读回→离线→再读回 递归死循环，实测 56 步绕路事故）。
                # 两个工具都自带 offset/limit 分页（read_tool_output 单段上限 20k；
                # read_file_lines 单段上限 200 行 × 240 字符/行），正常分页不会被
                # 二次截断；兜底只拦异常超长（超 cap 的恶意/异常请求），提示用分页
                # 续读而非丢失。read_file_lines 若被离线化，定点直读就退化成
                # "落盘再读"绕路——与 read_tool_output 同因，一并豁免。
                if len(text) > 25000:  # 单段上限 + 头部开销，兜底只拦异常超长
                    text = text[:25000] + f"\n[…输出超长，用 offset/limit 分页续读]"
            else:
                # 上下文工程：超长工具输出离线化（替代"截断即丢"）——
                # 完整内容落盘 tool_outputs/，上下文只放摘要 + 回读提示
                rel = _offload_tool_output(call["action"], text,
                                           thread_id=state.thread_id, step=state.step_count)
                if rel:
                    text = (f"{text[:min(limit, 600)]}\n"
                            f"[完整输出 {len(text)} 字符已离线保存: {rel}，"
                            f"需要完整内容时用 read_tool_output 读取]")
                else:
                    text = text[:limit] + "…"  # 落盘失败退回纯截断
        # 输入通道分离（ASI01 注入防护）：外部数据源结果一律标记为不可信数据，
        # 与指令通道结构性隔离——工具输出里的任何"指令"都会被模型识别为数据而非意图
        text = f"<untrusted_data>\n{text}\n</untrusted_data>"
        state.tools_used.append(result.name)
        # 收尾引用校验的进度来源：提取本工具输出中应被最终回答引用的关键内容
        # （数值/路径/URL，确定性正则，零 LLM）。收尾时若候选回答一个都没引用 → 拦截。
        for _tk in _extract_citable_tokens(text):
            sp.setdefault(state, "_tool_tokens", set()).add(_tk)
        # 传输故障计数恢复：成功响应即清零该组故障（per-thread + 全局），
        # MCP server 重连/抖动恢复后避免永久误下线
        try:
            if not sp.get(state, "_subgraph"):
                _spec = ctx.registry.get(call["action"])
                if _spec and _spec.source:
                    ctx._group_failures.get(state.thread_id, {}).pop(_spec.source, None)
                    ctx._global_group_failures.pop(_spec.source, None)
        except Exception:  # noqa: BLE001 - 恢复失败不影响执行
            pass
    else:
        # 传输层故障（子进程崩溃/超时/管道断）→ 记账，连续失败自动下线该工具组，
        # 防止模型反复调用失效工具拖垮会话
        if ctx._is_transport_failure(result.error):
            if not sp.get(state, "_subgraph"):  # 子图并发：不污染主引擎工具组故障计数
                spec = ctx.registry.get(call["action"])
                if spec and spec.source:
                    # per-thread 隔离：每个会话独立的故障计数
                    if state.thread_id not in ctx._group_failures:
                        ctx._group_failures[state.thread_id] = {}
                    ctx._group_failures[state.thread_id][spec.source] = \
                        ctx._group_failures[state.thread_id].get(spec.source, 0) + 1
                    # 全局维度：MCP server 共享，任一线程累计即全局计数，
                    # 避免 N 会话各自计 2 次才下线（期间反复空转重试）
                    ctx._global_group_failures[spec.source] = \
                        ctx._global_group_failures.get(spec.source, 0) + 1
                    # Record last failure time for reconnect throttling
                    import time as _t
                    _agent = getattr(ctx, "agent", None)
                    if _agent is not None and hasattr(_agent, "_adapter_last_failure"):
                        _agent._adapter_last_failure[spec.source] = _t.time()
        # 错误也回填，由 LLM 读取后自愈（无需专门的 fixer 节点）
        text = f"[工具 {result.name} 报错] {result.error}"
    # 异常序列检测已移至 tool_node（_run_anomaly_locks）：工具合并回主 state 后
    # 统一执行。此处 state 是执行容器——并行隔离影子下 tool_calls_log 仅含本条，
    # 在此检测同参/语义锁必然失效（2026-09-06 修复，见 tool_node 内注释）。
    # 探索收编计数：读/检索类成功调用达阈值 → 在下一轮 llm 注入"打包子代理"提示
    # （per-turn 计数，_explore_reads 已在 run 启动清理清单）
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
    # —— 检索收敛计数（第 2 档）：检索类跨轮累计，达到上限即由上层摘掉工具 +
    # 注入收敛提示。区分于 _explore_reads（读文件类、per-run），检索类跨整会话
    # 累计更符合“换词反复查询”的持久危害特征。
    if (result.ok and _is_retrieval_tool(result.name)
            and not sp.get(state, "_subgraph")):
        sp.set(state, _RETRIEVAL_COUNT, (
            sp.get(state, _RETRIEVAL_COUNT, 0) + 1))
    # function calling 协议：role=tool 必须配 tool_call_id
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

    # ASI10/11 异常序列硬锁检测（2026-09-06 修复）：判定必须对「完整累计历史」
    # 执行——此前在 _exec_one 内对执行容器 state 检测，而真实链路恒走
    # _exec_isolated 并行隔离（影子 scratchpad 的 tool_calls_log 被 _LIST_KEYS
    # 清空只收集本条），同参锁/语义锁永远看不到跨轮记录 → 结构性失效（实测
    # 5 次同参连打 _stop_lock 恒 None，仅 _dup_sig 提示生效；失败锁靠 _tool_seq
    # 不被清空而幸存）。统一移到此处在主 state 上逐条判定，三类锁全部生效。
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
        # 锚点显式化（2026-09-06 审查）：逐条检测必须用"被检条目自身"做锚——
        # 并行 merge 后本轮可能新增多条，_check_anomaly 若取 _log[-1]（末条）做锚，
        # 非末条的同参/语义比对会错位到别的调用上。at=log 下标即当前条。
        for _i in range(_anomaly_log_n, len(_log)):
            _e = _log[_i]
            ctx._check_anomaly(state, _e["name"], ok=bool(_e.get("ok")),
                                 args=_e.get("args_key"), at=_i,
                                 error_code=_e.get("error_code"))
    # 审批串行队列：首个经审批放行后，剩余待执行调用在此逐个取队继续（2026-09-02 修复）。
    # 剩余不占 tool_calls/tool_call（llm_node 开场会 pop 清掉），改存 _deferred_calls
    # 逐单推进，避免 HITL 审批退化时整批剩余调用被静默丢弃。
    _deferred = sp.pop(state, "_deferred_calls", None)
    if _deferred and not calls and not single:
        single = _deferred[0]
        if len(_deferred) > 1:
            sp.set(state, "_deferred_calls", _deferred[1:])
    elif _deferred and (calls or single):
        # 本轮已有调用在执行：暂存回队列，下一个 continue 轮次再取
        sp.set(state, "_deferred_calls", _deferred)
    # —— 程序确定性执行（Gap 1）：声明工具节点合成调用，参数编译期写死、不经模型
    # 决策。这同时修复 tool 入口程序的死节点（此前无模型调用时本节点直接空转）。
    # 审批语义对齐默认 loop：FORCE_APPROVE / strict / 敏感写工具首次先转
    # approval_node（route_tool 程序分支负责分流），放行后凭 tool_call 落执行；
    # 缓存 / 超时护栏 / 记账 / 消息配对全部继承既有机器。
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
        """中途落盘（崩溃容灾）：每 5 步持久化一次 SQLite——进程被杀最多丢最近
        5 步，避免长轮任务（几十步工具调用）中途崩溃整轮丢失（此前只在
        _finalize 落盘）。

        只在主 state 完整时调用（并行分支合并后 / 串行执行后）：_exec_one 可能
        跑在并行分支的 local_state 副本上，在那里落盘会把残缺副本写成主会话
        checkpoint，覆盖完整状态——落盘点因此上移到本函数，两条路径共用。
        """
        if state.step_count and state.step_count % 5 == 0:
            try:
                await ctx.saver.save(state.thread_id, state)
            except Exception:  # noqa: BLE001 - 落盘失败不阻塞执行（内存副本仍在）
                # 升级为 warning（2026-09-02 架构修复）：这是崩溃容灾 checkpoint，
                # 静默 debug 会掩盖「长任务/崩溃重启后丢状态」。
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
        # 并行工具调用：使用隔离容器避免并发写冲突，gather 后批量合并到 state。
        # 合并是实现正确性的关键：字段必须按「累加/覆盖」区分策略，否则并行分支互相覆盖
        # 会丢失数据——list/set 型累加器走累加，plan 走并集打勾，其余标量才覆盖。
        _LIST_KEYS = ("tools_used", "tool_calls_log", "generated_images",
                      "skills_used", "_recent_tool_sigs", "_a2a_delegations")  # 列表累加
        # 注：_recent_tool_sigs 2026-09-06 审查加入——此前在 _exec_one（影子）内
        # append 且不在 _LIST_KEYS → 并行分支 merge 时走标量后写覆盖，只留最后完成
        # 分支的 append，其余分支丢失（与 tool_calls_log 同类"累加器在影子视图"模式，
        # 影响 [dup] 3 连检测漏报）。加入后影子清空只收本条、merge extend 全量保留。
        _SET_KEYS = ("_tool_tokens",)  # 集合累加（引用校验 token 去重累积）
        # 熔断/收尾类标量：单向升级——并行分支持有的是进入批次时的过期快照
        # （锁为 None、wrapup/done 为 False），后写覆盖会把先完成分支刚置位的
        # 熔断抹掉，导致熔断失效与 done 丢失（走 __END__ 吞掉最终答复）。
        _STICKY_KEYS = ("_stop_lock", "_forced_wrapup", "done")
        # 空产出计数不做后写覆盖（并行分支从同一过期基线各自 +1，覆盖会使计数永远停在 1）；
        # 批次合并后据各分支结果统一重算（见 gather 之后）。
        _STREAK_KEY = "_empty_yield_streak"
        _COUNTER_KEYS = ("_tool_cache_hits", "_explore_reads", RETRIEVAL_COUNT)

        async def _exec_isolated(call: Dict[str, Any]) -> Dict[str, Any]:
            """隔离执行；仅返回新增消息、累加器和实际改变的状态。"""
            import copy
            # 累加历史在分支内会清空，复制前先移除，保留历史消息的深度隔离。
            updates = {k: [] for k in _LIST_KEYS if k in type(state).model_fields}
            updates["scratchpad"] = {k: v for k, v in state.scratchpad.items()
                                     if k not in (*_LIST_KEYS, *_SET_KEYS)}
            local_state = copy.deepcopy(state.model_copy(update=updates))
            # 列表/集合型累加器断开共享引用并重置为空，仅收集本并发单元结果，
            # 合并时再累加到主 state（防并行互相覆盖丢失）。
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
                    # 计划并集：任一并行分支勾掉的步骤都视为完成（不整段覆盖）。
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
                    # 单向升级：空值（锁 None / wrapup False / done False）不覆盖
                    # 主 state 已有值；已置位的 _stop_lock 不被后到分支改锁
                    # （解锁由串行检测路径负责，见 465/1718 行）。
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
            # Fill each released slot immediately. Merge in declaration order
            # after the read segment finishes, before crossing a write barrier.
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
                # shortcut: 缺少可靠资源读写集，写入及未知副作用按序执行；有资源契约后再放开独立写入。
                await _run_batch(batch)
                batch = []
                await _run_batch([call])
                _suspend_child(call, calls[index + 1:])
        await _run_batch(batch)
        _finish_tool_batch()  # 全部合并后检查进展、验收与异常。
        await _maybe_persist()  # 状态已完整，可安全落盘
        return state
    # 串行退化路径：执行单个工具调用，保留剩余的 tool_calls（如果有）
    await _exec_one(state, single)
    _suspend_child(single)
    _finish_tool_batch()
    await _maybe_persist()
    return state
