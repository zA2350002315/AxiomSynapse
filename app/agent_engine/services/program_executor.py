"""ProgramExecutionService — 程序路由、执行、腐烂自愈、编译生产与自动编译服务。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger("synapse_agent.agent_engine.program")

class ProgramExecutionService:
    """显式组合的程序执行与编译服务（依赖注入 agent）。"""

    _AC_STOP = (
        "继续", "接着", "然后呢", "再说一遍", "详细说", "展开说", "细说", "什么意思",
        "啥意思", "能不能", "可以吗", "是吗", "是吗？", "为什么", "为啥", "凭什么",
        "谢谢你", "谢谢", "再见", "你好", "在吗", "你是谁", "你能做什么", "会做什么",
        "明白了", "了解", "哈哈", "嗯嗯", "好的吧", "换一个", "换种", "重新来",
        "再试一次", "再跑一遍", "再编译", "换个", "上次那个", "刚才那个", "之前说",
    )

    _AC_TASK_MARKS = (
        "帮我", "请把", "请帮我", "整理", "汇总", "生成", "分析", "统计", "对比",
        "检查", "体检", "汇报", "报告", "做成", "制作", "列出", "找出", "计算",
        "翻译", "总结", "写份", "写一份", "生成一份", "跑一遍", "执行", "抽取",
        "提取", "归档", "分类", "合并", "拆分", "转换成", "可视化", "编译成程序",
    )

    _AC_TOOL_NAMES = (
        "memory_tidy", "tavily", "context7", "imagegen", "filesystem", "read_file",
        "write_file", "subagent", "delegate", "sqlite",
    )

    _AC_TOOL_GENERIC = (
        "查库", "搜一下", "搜索", "读文件", "写文件", "生成图片", "画一张",
        "读出来", "读取", "查一下", "跑一下",
    )

    _AC_CONSULT = (
        "区别", "吗", "是不是", "对不对", "好不好", "有没有", "怎么样",
        "确认下", "确认一下", "什么意思",
    )

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    def _record_program_result(self, thread_id: str, result: dict, info: dict) -> dict:
        _agent = self._agent
        from app.services.state_schema import sp
        from app.memory import session_io
        result["program"] = info
        acceptance = info.get("acceptance")
        passed = acceptance.get("passed") if isinstance(acceptance, dict) else None
        if (info.get("id") and info.get("reused")
                and info.get("status") in ("verified", "failed")
                and info.get("version") is not None and isinstance(passed, bool)
                and ((info["status"] == "verified" and passed)
                     or (info["status"] == "failed" and not passed))):
            from app.program.runner import ProgramRegistry
            ProgramRegistry().record_feedback(
                info["id"], info["version"], passed=passed,
                scope=("structure" if acceptance.get("scope") == "query_structure"
                       else "business"))
        state = _agent.sessions.get(thread_id)
        if state is not None:
            sp.set(state, "_program_result", info)
            from app.memory import session_checkpoint
            if info.get("status") == "failed":
                state.error = info.get("reason") or "程序验收未通过"
                sp.set(state, "_truncated", True)
                session_checkpoint.mark_interrupted(thread_id, state)
            elif info.get("status") == "verified":
                session_checkpoint.mark_completed(thread_id, state)
            if (info.get("status") in ("verified", "failed") and (info.get("acceptance") or {}).get("scope") != "query_structure" and sp.get(state, "_program_artifact")
                    and not sp.get(state, "_acceptance_feedback_done")):
                passed = info["status"] == "verified"
                for memory_id in state.used_memories or []:
                    _agent._memory.feedback(memory_id, 0.5 if passed else -1.0)
                _agent._memory.add_scene(thread_id, "程序验收通过" if passed else "程序验收未通过")
                sp.set(state, "_acceptance_feedback_done", True)
            from app.graph_runtime.recovery import execution_summary
            result["execution"] = execution_summary(state)
            session_io.persist_session(_agent, thread_id, state)
        return result

    def _invalidate_program(self, art, reason: str) -> None:
        _agent = self._agent
        current = _agent._programs.get(art.id)
        if current is None or current != art:
            return  # A paused run must not disable or overwrite a replacement definition.
        art = current
        art.provenance.invalid_reason = reason
        _agent.set_program_enabled(art.id, False)
        _agent._persist_artifact(art)

    async def _verify_program_run(self, pid: str, thread_id: str, result: dict, art=None) -> dict:
        """The same business acceptance applies after direct execution, approval and recovery."""
        _agent = self._agent
        if result.get("pending"):
            return result
        from app.services.state_schema import sp
        from app.program.schema import ProgramArtifact
        from app.program.runner import ProgramRunner
        state = _agent.sessions.get(thread_id)
        if art is None:
            snapshot = sp.get(state, "_program_artifact") if state is not None else None
            art = ProgramArtifact.model_validate(snapshot) if snapshot else _agent._load_program_artifact(pid)
        failure = _agent._program_run_failed(result, thread_id)
        report = None
        if art is None:
            failure = "程序定义已不存在，无法验收恢复后的结果"
        elif not failure and art.acceptance.query_result:
            from app.program.lifecycle import check_query_result, query_tool_output
            calls = getattr(state, "tool_calls_log", [])
            query = art.acceptance.query_result
            raw = query_tool_output(state, calls[0]) if state and len(calls) == 1 and calls[0].get("ok") and calls[0].get("name") == query.tool else None
            passed = raw is not None and check_query_result(raw, query.structure)
            report = {"passed": passed, "details": [{"kind": "query_structure", "ok": passed}],
                      "scope": "query_structure"}
            if not passed:
                failure = "本次查询结果不可用或结构与已检查结果不符"
        elif not failure and (art.acceptance.tests or art.acceptance.artifacts):
            report = await asyncio.to_thread(ProgramRunner(art).accept)
            calls = getattr(state, "tool_calls_log", [])
            executed = not art.provenance.source_thread or (
                len(calls) == sum(n.kind == "tool" for n in art.nodes) and all(c.get("ok") for c in calls))
            if not executed:
                failure = "工具未完整成功执行，无法确认产物为本次生成"
            elif not report["passed"]:
                failure = "产物或测试检查未通过"
            elif art.acceptance.tests and art.provenance.environment:
                from app.program.lifecycle import environment_change
                from app.infra.sandbox import _workdir
                changed = await asyncio.to_thread(environment_change, art, _agent.registry, _workdir())
                if changed:
                    failure = f"测试期间执行环境发生变化：{changed}"
        elif not failure and art.input_schema and art.provenance.compiled_by in ("manual", "auto"):
            from app.program.lifecycle import workspace_file
            from app.infra.sandbox import _workdir
            calls = getattr(state, "tool_calls_log", [])
            executed = len(calls) >= sum(n.kind == "tool" for n in art.nodes) and all(c.get("ok") for c in calls)
            details = [{"kind": "parameterized_run", "ok": executed}]
            output_checks_ok = True
            expected_outputs: list[str] = []
            for call in calls:
                for p in call.get("outputs") or []:
                    if isinstance(p, str) and p not in expected_outputs:
                        expected_outputs.append(p)
            _direct_file_writers = frozenset({"write_file", "append_file", "save_file", "export_file"})
            for node in art.nodes:
                if node.kind == "tool" and (node.tool or "").lower() in _direct_file_writers and isinstance(node.args, dict):
                    for key in ("path", "output_path", "file_path"):
                        raw_p = node.args.get(key)
                        if isinstance(raw_p, str) and raw_p and "{{" not in raw_p and raw_p not in expected_outputs:
                            expected_outputs.append(raw_p)
            if executed and expected_outputs:
                root = _workdir().resolve()
                bad_outputs: list[str] = []
                for raw_p in expected_outputs:
                    try:
                        verified = workspace_file(raw_p, root)
                        details.append({
                            "kind": "parameterized_output",
                            "test": str(verified),
                            "ok": True,
                            "output": f"产物已生成（{verified.stat().st_size} 字节）",
                        })
                    except (OSError, ValueError) as exc:
                        output_checks_ok = False
                        bad_outputs.append(str(exc))
                        details.append({
                            "kind": "parameterized_output",
                            "test": str(raw_p),
                            "ok": False,
                            "output": str(exc),
                        })
                if not output_checks_ok:
                    failure = "参数化程序产物检查未通过：" + "；".join(bad_outputs[:3])
            passed = bool(executed and output_checks_ok)
            report = {"passed": passed, "details": details}
            if not executed and not failure:
                failure = "工具未完整成功执行"
        graduated = False
        if failure:
            if art is not None and not art.input_schema:
                _agent._invalidate_program(art, failure)
            result["error"] = failure
        elif report is None:
            return result
        elif report.get("passed") and art is not None and art.input_schema:
            # 自动收录的参数化程序通过首次真实复用验收后，自动毕业为正式可路由程序（重启保留）
            live_art = _agent._programs.get(pid)
            if (live_art is not None
                    and live_art.provenance.compiled_by == "auto"
                    and live_art.input_schema
                    and not live_art.provenance.invalid_reason
                    and (not live_art.provenance.reuse_verified or pid not in _agent._routable_programs)):
                live_art.provenance.reuse_verified = True
                _agent._routable_programs.add(pid)
                graduated = True
                try:
                    _agent._persist_artifact(live_art)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[program] auto-graduate persist skip: %s", exc)
                try:
                    from app.program.runner import ProgramRegistry
                    ProgramRegistry().promote(pid, live_art.version)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[program] auto-graduate db skip: %s", exc)
                logger.info("[program] 自动程序 %s 经真实复用验收通过，已自动毕业为正式程序", pid)
        info = {
            "id": pid, "version": art.version if art else None,
            "status": "failed" if failure else "verified", "reason": failure,
            "reused": True, "acceptance": report,
        }
        if graduated:
            info["graduated"] = True
        return _agent._record_program_result(thread_id, result, info)

    def _route_program(self, message: str) -> Optional[str]:
        """路由决策（纯启发，无 LLM）。"""
        _agent = self._agent
        if not _agent._programs:
            return None
        from app.program.router import ProgramRouter
        msg = (message or "").strip()
        if msg.startswith("@program "):
            _tail = msg[len("@program "):].strip()
            return ProgramRouter.resolve_explicit(_tail.split()[0], _agent._programs.values()) if _tail else None
        if _agent._require_program_acceptance:
            _pool = [_agent._programs[p] for p in _agent._routable_programs
                     if p in _agent._programs]
            if not _pool:
                return None
            return ProgramRouter.match(message, _pool)
        return ProgramRouter.decide(message, _agent._programs.values())

    async def _llm_judge_program_reuse(
        self,
        message: str,
        *,
        model: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """轻量模型语义复用判断：在启发式未命中时，由模型判断是否应复用已有程序及提取参数。"""
        _agent = self._agent
        if os.environ.get("SA_LLM_PROGRAM_JUDGE", "1") == "0":
            return None
        if not getattr(_agent, "enable_llm_program_judge", True):
            return None
        msg = (message or "").strip()
        if len(msg) < 2 or not _agent._programs:
            return None
        router = getattr(_agent, "router", None)
        chat_fn = getattr(router, "chat", None)
        if not callable(chat_fn):
            return None

        candidates = []
        for pid, art in _agent._programs.items():
            if art.provenance.invalid_reason:
                continue
            is_routable = pid in _agent._routable_programs
            is_auto_param = bool(art.provenance.compiled_by == "auto" and art.input_schema)
            if not (is_routable or is_auto_param):
                continue
            params = {}
            if art.input_schema and isinstance(art.input_schema.get("properties"), dict):
                for k, v in art.input_schema["properties"].items():
                    params[k] = {
                        "type": v.get("type", "string") if isinstance(v, dict) else "string",
                        "description": (v.get("description") or "")[:60] if isinstance(v, dict) else "",
                        "required": k in (art.input_schema.get("required") or []),
                    }
            candidates.append({
                "id": pid,
                "capability": (art.capability or (art.task or {}).get("description") or pid)[:140],
                "outputs": list(art.outputs or [])[:4],
                "params": params,
            })
        if not candidates:
            return None
        # 轻量预筛：仅当请求与候选存在词面/意图关联，或属于「再做个/用之前的」类复用追问时才唤起裁判模型，避免闲聊白耗一次 LLM 调用
        _FOLLOWUP_RE = re.compile(r"(再做|再来|再跑|再执行|再用|上次|之前|同样|照样|复用|那个)")
        if not _FOLLOWUP_RE.search(msg):
            from app.program.selection import select_program_candidates
            raw_items = [
                {
                    "id": c["id"],
                    "capability": c["capability"],
                    "task_description": c["capability"],
                    "outputs": c["outputs"],
                    "routed": c["id"] in _agent._routable_programs,
                    "automatic_candidate": bool(
                        _agent._programs[c["id"]].provenance.compiled_by == "auto"
                        and not _agent._programs[c["id"]].provenance.invalid_reason
                    ),
                    "input_schema": _agent._programs[c["id"]].input_schema,
                }
                for c in candidates
            ]
            matched_ids = {p["id"] for p in select_program_candidates(msg, raw_items, include_candidates=True)}
            if not matched_ids:
                return None
            candidates = [c for c in candidates if c["id"] in matched_ids]
        candidates = candidates[:8]

        sys_prompt = (
            "你是程序复用裁判。判断用户请求是否适合直接复用下方候选程序之一。\n"
            "规则：\n"
            "1. 仅当用户目标与某个候选程序的核心能力一致，且若该程序有 required 参数、你能从请求中准确提取时，才返回 reuse=true。\n"
            "2. 若用户明确要求「换一种风格/做个不同的/修改现有结果」或无匹配程序，返回 reuse=false。\n"
            "3. 严格只输出单行 JSON，不要 markdown 代码块或多余文字：\n"
            '{"reuse": true/false, "program_id": "id或null", "arguments": {}, "reason": "15字内原因"}'
        )
        user_payload = json.dumps({"request": msg, "candidates": candidates}, ensure_ascii=False)
        _model = None
        if hasattr(router, "resolve_tier"):
            try:
                _model = router.resolve_tier("cheap")
            except Exception:
                _model = None
        _model = _model or model or getattr(_agent, "default_model", None)
        try:
            resp = await asyncio.wait_for(
                chat_fn(
                    [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_payload}],
                    model=_model,
                    temperature=0.0,
                    max_tokens=200,
                ),
                timeout=6.0,
            )
            raw = getattr(resp, "content", None) or (resp if isinstance(resp, str) else "")
            m = re.search(r"\{[\s\S]*\}", raw)
            if not m:
                return None
            decision = json.loads(m.group(0))
            if not isinstance(decision, dict) or not decision.get("reuse"):
                return None
            pid = str(decision.get("program_id") or "").strip()
            valid_ids = {c["id"] for c in candidates}
            if pid not in valid_ids:
                return None
            art = _agent._programs.get(pid)
            if art is None:
                return None
            args = decision.get("arguments")
            if not isinstance(args, dict):
                args = {}
            if art.input_schema:
                req = art.input_schema.get("required") or []
                if any(k not in args or args[k] in (None, "") for k in req):
                    logger.info("[program:llm-judge] 候选 %s 缺少必填参数，回退主循环", pid)
                    return None
            else:
                args = None
            reason = str(decision.get("reason") or "")[:80]
            logger.info("[program:llm-judge] 模型判定复用程序 %s (reason=%s)", pid, reason)
            return {"program_id": pid, "arguments": args, "reason": reason}
        except Exception as exc:  # noqa: BLE001 - 裁判失败不影响主流程
            logger.debug("[program:llm-judge] skip: %s: %s", type(exc).__name__, exc)
            return None

    async def run_program(self, pid: str, thread_id: str, user_message: str,
                          model: Optional[str] = None, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """显式运行某个程序（绕过路由，直接走编译路径）。"""
        _agent = self._agent
        async with _agent._lock_for(thread_id):
            return await _agent._exec_program(pid, thread_id, user_message, model=model, arguments=arguments,
                                            explicit=True)

    async def _exec_program(self, pid: str, thread_id: str, user_message: str,
                            model: Optional[str] = None,
                            max_recompiles: int = 1, arguments: Optional[Dict[str, Any]] = None,
                            explicit: bool = False) -> Dict[str, Any]:
        _agent = self._agent
        started = time.perf_counter()
        try:
            result = await _agent._exec_program_inner(
                pid, thread_id, user_message, model=model,
                max_recompiles=max_recompiles, arguments=arguments, explicit=explicit)
        except Exception:
            artifact = _agent._programs.get(pid)
            if artifact is not None:
                from app.program.runner import ProgramRegistry
                ProgramRegistry().record_run(
                    pid, artifact.version, status="failed",
                    duration_ms=(time.perf_counter() - started) * 1000)
            raise
        info = result.get("program") or {}
        status = ("pending" if result.get("pending") or info.get("status") == "pending"
                  else info.get("status"))
        if status not in ("verified", "failed") and result.get("error"):
            status = "failed"
        artifact = _agent._programs.get(pid)
        version = info.get("version") or (artifact.version if artifact else None)
        if status in ("verified", "failed", "pending") and version is not None:
            from app.program.runner import ProgramRegistry
            ProgramRegistry().record_run(
                pid, version, status=status,
                duration_ms=(time.perf_counter() - started) * 1000)
        return result

    async def _exec_program_inner(self, pid: str, thread_id: str, user_message: str,
                                  model: Optional[str] = None,
                                  max_recompiles: int = 1, arguments: Optional[Dict[str, Any]] = None,
                                  explicit: bool = False) -> Dict[str, Any]:
        """程序运行核心：物化局部图 → 运行（不改全局，无需还原）。"""
        _agent = self._agent
        art = _agent._load_program_artifact(pid)
        if art is None:
            if explicit:
                return {"error": f"程序 {pid} 未注册"}
            logger.info("[program-route:%s] 程序 %s 未注册，回退默认 loop", thread_id[-8:], pid)
            return await _agent._run_impl(thread_id, user_message, model=model)
        if art.provenance.source_thread:
            changed = art.provenance.invalid_reason or await asyncio.to_thread(_agent._check_program_rot, art)
            if changed:
                _agent._invalidate_program(art, changed)
                info = {"id": pid, "version": art.version, "status": "invalidated",
                        "reason": changed, "reused": False}
                if explicit or user_message.strip().startswith("@program "):
                    return _agent._record_program_result(thread_id, {"error": changed, "reply": ""}, info)
                result = await _agent._run_impl(thread_id, user_message, model=model)
                info["fallback"] = True
                return _agent._record_program_result(thread_id, result, info)
        await _agent._program_lock.acquire()
        lock_held = True
        program_ctx: Optional[Dict[str, Any]] = None
        last_res: Dict[str, Any] = {"error": f"程序 {pid} 运行未产出结果"}
        try:
            for attempt in range(max_recompiles + 1):
                rot = await asyncio.to_thread(_agent._check_program_rot, art)
                if rot and art.provenance.compiled_by == "manual":
                    return {"error": f"程序 {pid} 腐烂（manual 归属，不自动重编译）：{rot}"}
                if rot:
                    if art.provenance.source_task:
                        logger.warning("[program-rot:%s] 程序 %s 腐烂：%s；尝试重编译自愈", thread_id[-8:], pid, rot)
                        try:
                            art = await _agent._recompile_program(
                                pid, art.provenance.source_task, feedback=rot, model=model)
                        except Exception as exc:  # noqa: BLE001
                            return {"error": f"程序 {pid} 腐烂且重编译失败：{rot} → {type(exc).__name__}: {exc}"}
                    else:
                        return {"error": f"程序 {pid} 已腐烂且无法自愈（缺少 source_task）：{rot}"}

                try:
                    bound = art.bind_inputs(arguments)
                except ValueError as exc:
                    return {"error": str(exc), "program": {"id": pid, "status": "invalid_input", "reused": False}}
                program_ctx = {
                    "program_id": art.id,
                    "budget": art.budget.model_dump(),
                    "artifact": bound.model_dump(mode="json"),
                }
                from app.tools_builtin.kernel import _CALL_CHAIN
                program_ctx["call_chain"] = list(_CALL_CHAIN.get())
                _t0 = time.monotonic()
                from app.agent_engine import build_graph
                local_app = build_graph(_agent, spec=bound.to_graph_spec(),
                                        assign_global=False)
                _ms = round((time.monotonic() - _t0) * 1000, 3)
                try:
                    _agent.ledger.record_compile(art.id, _ms, len(art.nodes))
                except Exception as _exc:  # noqa: BLE001 - 观测层故障绝不影响主流程
                    logger.debug("[ledger] record_compile skip: %s", _exc)
                logger.info("[program-route:%s] 命中程序 %s，物化 %d 节点运行（编译 %sms）", thread_id[-8:], art.id, len(art.nodes), _ms)
                _agent._program_lock.release()
                lock_held = False
                try:
                    last_res = await _agent._run_impl(thread_id, user_message,
                                                    model=model, app=local_app,
                                                    program=program_ctx)
                finally:
                    await _agent._program_lock.acquire()
                    lock_held = True

                if last_res.get("pending"):
                    return last_res
                fail = _agent._program_run_failed(last_res, thread_id)
                if not fail:
                    return await _agent._verify_program_run(pid, thread_id, last_res, bound)
                if art.provenance.source_thread:
                    return await _agent._verify_program_run(pid, thread_id, last_res, bound)
                state = _agent.sessions.get(thread_id)
                if state is not None and state.tool_calls_log:
                    return await _agent._verify_program_run(pid, thread_id, last_res, bound)
                if art.provenance.compiled_by == "manual":
                    return {"error": f"程序 {pid} 运行失败（manual 归属，不自动重编译）：{fail}"}
                if attempt >= max_recompiles or not art.provenance.source_task:
                    return last_res   # 如实返回失败，不兜底
                logger.warning("[program-recompile:%s] 运行失败：%s；尝试重编译", thread_id[-8:], fail[:200])
                try:
                    art = await _agent._recompile_program(
                        pid, art.provenance.source_task, feedback=fail, model=model)
                except Exception as exc:  # noqa: BLE001
                    return {"error": f"程序 {pid} 运行失败后重编译失败：{fail} → {type(exc).__name__}: {exc}"}
            return last_res
        finally:
            if lock_held:
                _agent._program_lock.release()

    def _check_program_rot(self, art) -> Optional[str]:
        """程序腐烂检测（环境漂移）。返回腐烂原因字符串或 None。"""
        _agent = self._agent
        if art.provenance.environment:
            from app.program.lifecycle import environment_change
            from app.infra.sandbox import _workdir
            changed = environment_change(art, _agent.registry, _workdir())
            if changed:
                return changed
        try:
            live = {t.name for t in _agent.registry.list_tools()}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[rot] registry 不可用，跳过工具存在性检测: %s", exc)
            live = None
        if live is not None:
            missing = sorted({n.tool for n in art.nodes
                              if n.kind == "tool" and n.tool and n.tool not in live})
            if missing:
                return "以下工具节点已不存在于当前环境：" + ", ".join(missing)
        topo = art.validate_topology()
        if topo:
            return "拓扑校验失败：" + "; ".join(topo[:3])
        return None

    async def _recompile_program(self, pid: str, task: str, *,
                                 feedback: Optional[str] = None,
                                 model: Optional[str] = None):
        """用 source_task 重新编译（自愈）。feedback 为上次失败/腐烂原因，注入模型作修正提示。"""
        _agent = self._agent
        tool_names = [t.name for t in _agent.registry.list_tools()]
        out = await _agent.produce_program(
            task, tools=tool_names, model=model, register=False, feedback=feedback)
        from app.program.schema import ProgramArtifact
        new_art = ProgramArtifact.model_validate(out)
        if new_art.id != pid:
            logger.warning(
                "[program-recompile] %s 重编译输出 id=%r ≠ pid，强制归属回 pid（身份连续）",
                pid, new_art.id)
            new_art.id = pid
        _agent.register_program(new_art)
        logger.info("[program-recompile:%s] 已用 source_task 重编译为 v%s（%d 节点），重新过验收门", pid, new_art.version, len(new_art.nodes))
        return new_art

    async def run_baseline(self, pid: str, thread_id: str, user_message: str,
                           model: Optional[str] = None) -> Dict[str, Any]:
        """跑一次默认 loop（同任务），把成本记到 ledger 的 ``loop:<pid>`` 标签下。"""
        _agent = self._agent
        async with _agent._lock_for(thread_id):
            return await _agent._run_impl(thread_id, user_message, model=model,
                                        baseline_pid=pid)

    def amortize_program(self, pid: str, runs: int = 10,
                         compile_cost: int = 0,
                         loop_per_run: Optional[int] = None) -> Dict[str, Any]:
        """接通 ledger.amortize：返回该程序的编译摊销曲线。"""
        _agent = self._agent
        return _agent.ledger.amortize(
            pid, compile_cost=compile_cost, runs=runs, loop_per_run=loop_per_run)

    async def produce_program(self, task: str, *, tools=None, model: Optional[str] = None,
                              register: bool = False,
                              max_retries: int = 2,
                              feedback: Optional[str] = None) -> Dict[str, Any]:
        """Stage 1 生产者：把自然语言任务编译成 ProgramArtifact（compiled_by="llm"）。"""
        _agent = self._agent
        from app.program.producer import ProgramProducer

        async def _call(messages, m=None):
            _model = m or _agent._active_model()
            if hasattr(_agent.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await _agent.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            r = await _agent.router.chat(messages, model=_model)
            return getattr(r, "content", None) or (r if isinstance(r, str) else "")

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        art = await producer.produce(task, tools=tools, model=model, feedback=feedback)
        out = art.model_dump()
        out["_produced"] = True
        out["_source_task"] = task
        if register:
            try:
                pid = _agent.register_program(art)
                out["_registered_as"] = pid
            except Exception as exc:  # noqa: BLE001 - 登记失败不影响已编译产物返回
                out["_register_error"] = f"{type(exc).__name__}: {exc}"
        return out

    async def _run_artifact_once(self, art, thread_id: str, user_message: str,
                                 model: Optional[str] = None) -> Dict[str, Any]:
        """物化并真实运行一个工件一次（重编译回路的运行期验证用）。"""
        _agent = self._agent
        art = art.bind_inputs()
        async with _agent._program_lock:
            program_ctx = {
                "program_id": art.id,
                "budget": art.budget.model_dump(),
                "artifact": art.model_dump(mode="json"),
            }
            from app.agent_engine import build_graph
            local_app = build_graph(_agent, spec=art.to_graph_spec(),
                                    assign_global=False)
        return await _agent._run_impl(thread_id, user_message, model=model,
                                    app=local_app, program=program_ctx)

    def _program_run_failed(self, res, thread_id: str) -> Optional[str]:
        """运行结果失败检测（与 _artifact_run_check 同源判定）。返回失败原因或 None。"""
        _agent = self._agent
        st = _agent.sessions.get(thread_id)
        if st is not None and getattr(st, "error", None):
            return f"程序执行出错：{st.error}"
        if st is not None:
            for _e in (st.tool_calls_log or []):
                if _e.get("ok") is False and _e.get("error"):
                    _err = str(_e["error"])
                    if "invalid_params" in _err or "参数校验失败" in _err:
                        return (f"工具 {_e.get('name', '?')} 参数校验失败"
                                f"（必填参数缺失或非法）——tool 节点的 args 必须填全"
                                f"该工具 schema 的必填字段")
                    return f"工具 {_e.get('name', '?')} 未成功：{_err[:500]}"
        if isinstance(res, dict):
            if res.get("error"):
                return f"程序执行出错：{res['error']}"
            if res.get("pending"):
                return "程序执行挂起（hitl 需人工审批），无法自动验证"
            if not res.get("reply"):
                return "程序运行结束但未产出 final_output（reply 为空）"
        return None  # 通过

    async def _artifact_run_check(self, art, thread_id: str, user_message: str,
                                  model: Optional[str] = None) -> Optional[str]:
        """运行期检查：真跑一次工件，返回运行错误字符串或 None（通过）。"""
        _agent = self._agent
        try:
            res = await _agent._run_artifact_once(art, thread_id, user_message, model)
        except Exception as exc:  # noqa: BLE001
            return f"程序执行抛异常：{type(exc).__name__}: {exc}"
        return _agent._program_run_failed(res, thread_id)

    async def produce_and_run(self, task: str, *, tools=None, model: Optional[str] = None,
                              run_thread_id: str, run_user_message: str,
                              register: bool = False,
                              register_verified: bool = False,
                              max_retries: int = 2) -> Dict[str, Any]:
        """静态编译可重试；真实执行仅一次，返回工件、验证状态及本次运行结果。"""
        _agent = self._agent
        from app.program.producer import ProgramProducer, ProduceError

        async def _call(messages, m=None):
            _model = m or _agent._active_model()
            if hasattr(_agent.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await _agent.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            r = await _agent.router.chat(messages, model=_model)
            return getattr(r, "content", None) or (r if isinstance(r, str) else "")

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        try:
            art = await producer.produce(task, tools=tools, model=model)
        except ProduceError as exc:
            return {
                "error": "produce_and_run 失败（重试耗尽，静态或运行期始终不通过）",
                "attempts": producer.last_calls,
                "last_run_error": (exc.errors[-1] if exc.errors else ""),
                "details": exc.errors,
                "raw_last": exc.raw,
            }
        run_result = await _agent._run_artifact_once(art, run_thread_id, run_user_message, model)
        failure = _agent._program_run_failed(run_result, run_thread_id)
        out = art.model_dump()
        out["_produced"] = True
        out["_source_task"] = task
        out["_run_result"] = run_result
        out["_run_verified"] = failure is None
        if failure:
            out["last_run_error"] = failure
        out["attempts"] = producer.last_calls
        if register:
            try:
                pid = _agent.register_program(art, verified_ok=register_verified and failure is None)
                out["_registered_as"] = pid
            except Exception as exc:  # noqa: BLE001
                out["_register_error"] = f"{type(exc).__name__}: {exc}"
        return out

    def _looks_programmable(self, message: str) -> bool:
        """判定闸：这条消息是否疑似「可程序化的多步工具型新任务」。"""
        _agent = self._agent
        msg = (message or "").strip()
        if len(msg) < 12:
            return False
        if msg.startswith(("@program ", "/")):
            return False
        if any(s in msg for s in _agent._AC_STOP):
            return False
        marks = sum(1 for s in _agent._AC_TASK_MARKS if s in msg)
        if marks >= 2:
            return True
        if any(s in msg for s in _agent._AC_CONSULT):
            return False
        if any(t in msg.lower() for t in _agent._AC_TOOL_NAMES):
            return True
        generic = any(t in msg for t in _agent._AC_TOOL_GENERIC)
        return bool(generic and marks >= 1)

    async def _maybe_auto_compile(self, message: str, thread_id: str,
                                  model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """编译后在当前会话执行一次，直接返回真实结果，不重放外部副作用。"""
        _agent = self._agent
        if not _agent.enable_auto_compile:
            return None
        if _agent._ac_attempts.get(thread_id, 0) >= _agent._ac_max_per_thread:
            return None
        if not _agent._looks_programmable(message):
            return None
        _agent._ac_attempts[thread_id] = _agent._ac_attempts.get(thread_id, 0) + 1
        try:
            tools = _agent._build_tools(thread_id) if _agent.registry else None
            res = await _agent.produce_and_run(
                message,
                tools=tools, model=model,
                run_thread_id=thread_id, run_user_message=message,
                register=True, register_verified=True)
        except Exception as exc:  # noqa: BLE001 - 自动生产任何异常都降级，不阻断对话
            logger.warning("[auto-compile:%s] 自动生产异常，停止本次执行：%s: %s",
                           thread_id[-8:], type(exc).__name__, exc)
            return {"error": f"自动编译或执行失败：{type(exc).__name__}: {exc}", "reply": ""}
        return res.get("_run_result")
