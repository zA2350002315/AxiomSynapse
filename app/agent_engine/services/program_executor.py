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
            calls = getattr(state, "tool_calls_log", [])
            executed = len(calls) >= sum(n.kind == "tool" for n in art.nodes) and all(c.get("ok") for c in calls)
            report = {"passed": executed, "details": [{"kind": "parameterized_run", "ok": executed}]}
            if not executed:
                failure = "工具未完整成功执行"
        if failure:
            if art is not None and not art.input_schema:
                _agent._invalidate_program(art, failure)
            result["error"] = failure
        elif report is None:
            return result
        return _agent._record_program_result(thread_id, result, {
            "id": pid, "version": art.version if art else None,
            "status": "failed" if failure else "verified", "reason": failure,
            "reused": True, "acceptance": report})

    def _route_program(self, message: str) -> Optional[str]:
        """路由决策（纯启发，无 LLM）。

        - 显式 ``@program <id>`` 指令最高优先，直接返回该 id（不受验收门限制——
          用户明确意图，运行失败有 recompile 自愈兜底）；
        - 否则按 match 规则匹配（关键词/正则/优先级）。验收门开启（默认）时只在
          「过验收」的程序池里匹配——无测试或未过的程序仅登记、不自动接管请求。
        未命中返回 None（走默认 loop）。
        """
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
        """程序运行核心：物化局部图 → 运行（不改全局，无需还原）。

        由 run_program（持锁）或 _run_impl 路由分支（已持锁）调用，自身不再加锁，
        直接调用 lock-free 的 _run_impl，避免 asyncio.Lock 重入死锁。

        激活层自愈（本次新增，非验证）：
        - **腐烂检测（rot）**：运行前复检程序引用的工具是否仍存在于 registry、拓扑是否
          仍合法；工具被卸载/改名即腐爛。能自愈（有 source_task）则重编译，否则明确报错。
        - **运行失败重编译**：运行结果失败（state.error / error / 挂起 / 无产出）时，若
          程序带 source_task 则把失败原因反馈回模型重编译并重跑，至多 max_recompiles 次；
          无 source_task 或次数耗尽则如实返回失败（绝不兜底伪装成功）。
        """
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
        # 并发防护（2026-09-11 重构）：物化改为构建**局部图**并经参数显式传给
        # _run_impl，不再改写实例级 graph_spec / self.app / _in_program_run /
        # _program_run——并发会话的默认 loop 与程序 run 各用各的图，互不串扰。
        # 程序锁仍保留：to_graph_spec + build_graph 非廉价，且同 pid 并发重编译
        # 会互相覆盖 _programs[pid]（注册表竞态），串行化更稳。
        await _agent._program_lock.acquire()
        lock_held = True
        program_ctx: Optional[Dict[str, Any]] = None
        last_res: Dict[str, Any] = {"error": f"程序 {pid} 运行未产出结果"}
        try:
            for attempt in range(max_recompiles + 1):
                # —— 腐烂检测（环境漂移）前置门 ——
                rot = await asyncio.to_thread(_agent._check_program_rot, art)
                if rot and art.provenance.compiled_by == "manual":
                    # 手写工件不被 LLM 自动重写（毒回路纪律）：腐烂如实报错，人工修订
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
                # 物化（编译）计时：to_graph_spec + build_graph 是一次性固定开销，
                # 落 ledger 供摊销曲线分母（墙钟 ms；token 维度由 amortize 显式传入）。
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
                # Nested calls need this lock too; only materialization/recompilation is serialized.
                _agent._program_lock.release()
                lock_held = False
                try:
                    last_res = await _agent._run_impl(thread_id, user_message,
                                                    model=model, app=local_app,
                                                    program=program_ctx)
                finally:
                    await _agent._program_lock.acquire()
                    lock_held = True

                # —— 运行失败 → 重编译自愈（至多 max_recompiles 次）——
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
                    # 手写工件运行失败：如实返回，不让 LLM 重写人工成果（毒回路纪律）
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
        """程序腐烂检测（环境漂移）。返回腐烂原因字符串或 None。

        当前仅检测最易发的两类腐爛（保持最小可用，不重型）：
        - tool 节点引用的工具已不存在于当前 registry（工具被卸载/改名）；
        - 拓扑合法性复检（防手工改库/版本错配导致的静默失效）。
        registry 不可用时不误报（返回 None，交给运行期真实失败信号）。
        """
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
        """用 source_task 重新编译（自愈）。feedback 为上次失败/腐烂原因，注入模型作修正提示。

        重编译成功会原地更新 self._programs[pid]，使后续路由/运行都使用新版工件。
        验收门（fail-closed）同样在重编译后重跑：新版工件只有再过 accept() 才保有
        自动路由资格，未过则从路由池剔除——防止「自愈侧门」绕过 register_program 的
        正门（旧 pid 凭旧版资格路由到未经受检的新工件）。
        """
        _agent = self._agent
        tool_names = [t.name for t in _agent.registry.list_tools()]
        out = await _agent.produce_program(
            task, tools=tool_names, model=model, register=False, feedback=feedback)
        from app.program.schema import ProgramArtifact
        new_art = ProgramArtifact.model_validate(out)
        if new_art.id != pid:
            # 重编译是「pid 的新版本」：身份必须保持 pid（路由/账本/前端均按 pid 引用）。
            # 模型若漂移输出新 id，强制归属回 pid——否则 _programs 双键 + 旧资格残留。
            logger.warning(
                "[program-recompile] %s 重编译输出 id=%r ≠ pid，强制归属回 pid（身份连续）",
                pid, new_art.id)
            new_art.id = pid
        # 走 register_program 正门：覆盖 _programs[pid] + 重跑验收门（过则入路由池 /
        # 未过则剔除）+ DB 登记。不直接 self._programs[pid] = new_art（那会绕开验收）。
        _agent.register_program(new_art)
        logger.info("[program-recompile:%s] 已用 source_task 重编译为 v%s（%d 节点），重新过验收门", pid, new_art.version, len(new_art.nodes))
        return new_art

    async def run_baseline(self, pid: str, thread_id: str, user_message: str,
                           model: Optional[str] = None) -> Dict[str, Any]:
        """跑一次默认 loop（同任务），把成本记到 ledger 的 ``loop:<pid>`` 标签下。

        供 amortize 当**真摊销分母**（默认 loop 每次全价 vs 编译产物重跑）。
        经 ``baseline_pid`` 参数抑制路由前置（复用其「不路由」语义），确保走纯默认
        loop 而非被重新路由进程序——否则 baseline 会自我污染。不再改写实例级状态
        （2026-09-11 并发修复：避免与并发会话互踩）。
        """
        _agent = self._agent
        async with _agent._lock_for(thread_id):
            return await _agent._run_impl(thread_id, user_message, model=model,
                                        baseline_pid=pid)

    def amortize_program(self, pid: str, runs: int = 10,
                         compile_cost: int = 0,
                         loop_per_run: Optional[int] = None) -> Dict[str, Any]:
        """接通 ledger.amortize：返回该程序的编译摊销曲线。

        - ``compile_cost``：程序作者化/编译的 token 成本（物化本身零 token，默认 0；
          若想体现「设计该程序花了多少 LLM token」可显式传入）。
        - ``loop_per_run``：默认 loop 单次成本；缺省自动取 ledger 里 ``loop:<pid>``
          的均值（需先 run_baseline 跑过）；无 baseline 则退化为程序自身均值并标
          ``baseline_estimated=True``（曲线不可信）。
        """
        _agent = self._agent
        return _agent.ledger.amortize(
            pid, compile_cost=compile_cost, runs=runs, loop_per_run=loop_per_run)

    async def produce_program(self, task: str, *, tools=None, model: Optional[str] = None,
                              register: bool = False,
                              max_retries: int = 2,
                              feedback: Optional[str] = None) -> Dict[str, Any]:
        """Stage 1 生产者：把自然语言任务编译成 ProgramArtifact（compiled_by="llm"）。

        经项目 LLMRouter 调 LLM（默认回退 self._active_model() / configured_default_model()）。
        register=True 时编译成功直接登记为 candidate。返回工件 dict（含 _produced 元信息）。
        ProduceError（重试耗尽 / 模型持续输出非法）由上抛，由 API 层转译，不静默吞掉。
        """
        _agent = self._agent
        from app.program.producer import ProgramProducer

        async def _call(messages, m=None):
            # 流式调用：程序编译是大请求（长 prompt + 长输出），
            # 流式的超时是"无数据间隔"而非总时长，避免被总时长超时掐断。
            _model = m or _agent._active_model()
            if hasattr(_agent.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await _agent.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            # 兜底：router 没有 stream_chat（测试 mock / 旧适配器），走普通 chat
            r = await _agent.router.chat(messages, model=_model)
            return getattr(r, "content", None) or (r if isinstance(r, str) else "")

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        # ProduceError（重试耗尽 / 模型持续输出非法）直接上抛，由 API 层转成 502 带错误明细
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
        """物化并真实运行一个工件一次（重编译回路的运行期验证用）。

        与 _exec_program 同款物化路径，但收 artifact 而非 pid（无需先登记）；
        局部图 + 参数注入（2026-09-11 并发修复），不改写实例级状态、不污染并发会话。
        运行期异常向上抛，由 _artifact_run_check 收敛。
        """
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
        """运行结果失败检测（与 _artifact_run_check 同源判定）。返回失败原因或 None。

        失败信号（任一即视为未跑通，需重编译）：
        - 节点失败（state.error 置位，最可靠，先于 res.error 检查）；
        - 返回结果带 error；- 命中 hitl 挂起（pending）；- 无 final_output（reply 空）。
        """
        _agent = self._agent
        st = _agent.sessions.get(thread_id)
        if st is not None and getattr(st, "error", None):
            return f"程序执行出错：{st.error}"
        # 确定性工具失败（invalid_params / 参数校验失败）= 程序的 args 声明错误：
        # 必然复现、不可自愈，放行会让坏程序带着坏参数进自动路由池自我复用
        # （实测 mcp-ecosystem-2026 的 tavily_extract 缺 urls 仍被影子验证放行）。
        # 视为验证不通过，把失败喂回重编译（编译 prompt 已要求填全必填参数）。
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
        # state.error 信号比 res 的 error 字段更可靠——finalize 有时只回错误摘要、
        # 不带 error key，否则会误判「运行通过」而谎报 _run_verified（真机 run-autumn-ark-1 即此坑）。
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
            # 流式调用：程序编译是大请求（长 prompt + 长输出），
            # 流式的超时是"无数据间隔"而非总时长，避免被总时长超时掐断。
            _model = m or _agent._active_model()
            if hasattr(_agent.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await _agent.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            # 兜底：router 没有 stream_chat（测试 mock / 旧适配器），走普通 chat
            r = await _agent.router.chat(messages, model=_model)
            return getattr(r, "content", None) or (r if isinstance(r, str) else "")

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        try:
            art = await producer.produce(task, tools=tools, model=model)
        except ProduceError as exc:
            # 重试耗尽（静态或运行期始终不通过）：返回诊断，不冒泡进 API 主流程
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
        """判定闸：这条消息是否疑似「可程序化的多步工具型新任务」。

        命中 → 值得现场编译一次程序现产现用；未命中 → 继续走既有 loop。
        设计纪律：宁缺毋滥（编译烧 token，闲聊/追问/短请求绝不触发）。
        """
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
        # 工具信号路径（单词/泛词）：咨询与确认句式先否决——「搜索和 tavily 有
        # 什么区别」「tavily 支持中文搜索吗」话题高度相关但意图是咨询，embedding
        # 实测切不开（D:\Agent\_embed_gate_probe.py：区间重叠 -0.162），句式是
        # 唯一可靠的反向信号；只否决此路径，不波及 marks>=2 的强执行信号。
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
            # 传完整 OpenAPI schema（含参数与必填标注），而非工具名列表：只给名字的话
            # 编译器无从知道必填参数，产出的程序会因 args 缺参在运行期 invalid_params
            # （实测 mcp-ecosystem-2026 的 tavily_extract 缺 urls）。用 _build_tools
            # 的输出（= 模型实际可见的工具集，含 SLOW 过滤），保证"编译即所见"。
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
        # A real run already happened: return it, including failure or pending approval.
        return res.get("_run_result")
