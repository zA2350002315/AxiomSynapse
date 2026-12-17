"""ProgramRegistryService — 程序注册、扫描、持久化、验收门与会话收录服务。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from app.services.state_schema import sp

logger = logging.getLogger("synapse_agent.agent_engine.program")

class ProgramRegistryService:
    """显式组合的程序注册与收录服务（依赖注入 agent）。"""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    def set_program_routing(self, on: bool) -> bool:
        """运行时切换路由前置（即时生效，无需重启）。"""
        _agent = self._agent
        _agent.enable_program_routing = bool(on)
        return _agent.enable_program_routing

    def register_program(self, source, *, verified_ok: bool = False,
                         persist: bool = True, acceptance_passed: Optional[bool] = None) -> str:
        """注册一个程序（供路由匹配）。source 可为："""
        _agent = self._agent
        from app.program.runner import ProgramRegistry, ProgramRunner
        from app.program.schema import ProgramArtifact
        _from_file = False
        if isinstance(source, ProgramArtifact):
            art = source.model_copy(deep=True)
        elif isinstance(source, dict):
            art = ProgramArtifact.model_validate(source)
        elif isinstance(source, (str, Path)):
            art = ProgramRunner.load(source).artifact
            _from_file = True
        else:
            raise TypeError(f"不支持的 program source 类型：{type(source)}")
        from app.infra.safe_paths import child_path
        child_path(Path.cwd(), art.id)
        local_snapshot = _from_file and Path(source).resolve() == (_agent._programs_dir() / f"{art.id}.json").resolve()
        errors = ProgramRunner(art).validate()
        if errors:
            raise ValueError("程序拓扑无效：" + "; ".join(errors))
        if verified_ok:
            art.provenance.run_verified = True
        if persist and (not _from_file or Path(source).resolve() !=
                        (_agent._programs_dir() / f"{art.id}.json").resolve()):
            _agent._persist_artifact(art)
        _agent._programs[art.id] = art
        if _agent._require_program_acceptance:
            _ok = _agent._program_accepted(art, run_recorded_tests=not local_snapshot) if acceptance_passed is None else acceptance_passed
            if _ok:
                _agent._routable_programs.add(art.id)
            else:
                _agent._routable_programs.discard(art.id)
                logger.warning(
                    "[program] %s 未过验收门（无测试或未通过），仅登记不参与自动路由", art.id)
            try:
                ProgramRegistry().register(art, acceptance_passed=1 if _ok else 0)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        else:
            _agent._routable_programs.add(art.id)
            try:
                ProgramRegistry().register(art)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        _agent._apply_registry_deprecations()
        logger.info("[program] 已注册程序 %s (v%s, 节点 %d)", art.id, art.version, len(art.nodes))
        return art.id

    def scan_programs_dir(self, directory: Optional[Union[str, Path]] = None) -> int:
        """启动时扫描程序目录并逐个注册（重启不丢注册表：count 不再归零）。"""
        _agent = self._agent
        base = Path(directory or os.environ.get("SA_PROGRAMS_DIR")
                    or _agent._programs_dir())
        if not base.is_dir():
            logger.info("[program] 程序目录不存在，跳过扫描: %s", base)
            return 0
        n = 0
        for p in sorted(base.glob("*.json")):
            try:
                _agent.register_program(p)
                n += 1
            except Exception as exc:  # noqa: BLE001 - 单工件失败不阻断启动
                logger.warning("[program] 启动注册失败（跳过）: %s → %s: %s", p.name, type(exc).__name__, exc)
        if n:
            logger.info("[program] 启动扫描注册 %d 个程序（共 %d 在册）", n, len(_agent._programs))
        return n

    def _programs_dir(self) -> Path:
        """程序工件持久层目录（落盘 / 启动扫描共用同一基准）。"""
        _agent = self._agent
        return Path(os.environ.get("SA_PROGRAMS_DIR")
                    or (Path(__file__).resolve().parents[3] / "programs"))

    def _persist_artifact(self, art) -> Path:
        """把工件写盘为 ``programs/<id>.json``（幂等覆盖，重启恢复的持久层）。"""
        _agent = self._agent
        d = _agent._programs_dir()
        d.mkdir(parents=True, exist_ok=True)
        from app.infra.safe_paths import child_path
        p = child_path(d, f"{art.id}.json")
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(art.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return p

    def _artifact_on_disk(self, pid: str) -> Optional[Path]:
        _agent = self._agent
        from app.infra.safe_paths import child_path
        p = child_path(_agent._programs_dir(), f"{pid}.json")
        return p if p.is_file() else None

    def _apply_registry_deprecations(self) -> None:
        """把登记处 DB 里已下线（status=deprecated）的程序移出自动路由池。"""
        _agent = self._agent
        try:
            from app.program.runner import ProgramRegistry
            rows = ProgramRegistry().list()
            for r in rows:
                current = _agent._programs.get(r.get("id"))
                if (r.get("status") == "deprecated" and current
                        and r.get("version") == current.version):
                    _agent._routable_programs.discard(r["id"])
        except Exception as exc:  # noqa: BLE001 - 状态库不可用不影响路由
            logger.debug("[program] deprecations sync skip: %s", exc)

    def unregister_program(self, pid: str) -> Dict[str, Any]:
        """彻底删除一个程序：内存注册表 + DB 登记处 + 磁盘工件文件三清。"""
        _agent = self._agent
        existed = pid in _agent._programs or pid in _agent._routable_programs
        _agent._programs.pop(pid, None)
        _agent._routable_programs.discard(pid)
        try:
            from app.program.runner import ProgramRegistry
            ProgramRegistry().delete(pid)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[program] registry delete skip: %s", exc)
        removed_file = None
        try:
            fp = _agent._artifact_on_disk(pid)
            if fp:
                fp.unlink()
                removed_file = str(fp)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s 工件文件删除失败: %s", pid, exc)
        if not existed:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        logger.info("[program] 已删除程序 %s（文件: %s）", pid, removed_file or '无')
        return {"ok": True, "id": pid, "removed_file": removed_file}

    def set_program_enabled(self, pid: str, enabled: bool) -> Dict[str, Any]:
        """下线/恢复单个程序：控制是否参与自动路由（注册保留，@program 显式直呼不受限）。"""
        _agent = self._agent
        art = _agent._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        try:
            from app.program.runner import ProgramRegistry
            reg = ProgramRegistry()
        except Exception as exc:  # noqa: BLE001
            reg = None
        if enabled:
            previous_reason = art.provenance.invalid_reason
            art.provenance.invalid_reason = None
            ok = False
            if not _agent._require_program_acceptance:
                ok = True
            else:
                ok = _agent._program_accepted(art)
            if ok:
                _agent._routable_programs.add(pid)
                _agent._persist_artifact(art)
            else:
                art.provenance.invalid_reason = previous_reason
                return {"ok": False, "error": f"程序 {pid} 未通过机器验收或环境检查，请补充可验证的验收条件后重试"}
            if reg:
                reg.promote(pid, art.version)
            note = "已恢复自动路由"
        else:
            _agent._routable_programs.discard(pid)
            if art.provenance.compiled_by == "auto" and not art.provenance.invalid_reason:
                art.provenance.invalid_reason = "已停用"
                _agent._persist_artifact(art)
            if reg:
                reg.deprecate(pid, art.version)
            note = "已下线（保留注册，不再参与自动复用）"
        return {"ok": True, "id": pid, "routed": pid in _agent._routable_programs, "note": note}

    def update_program_match(self, pid: str, *, keywords: Optional[List[str]] = None,
                             regex: Optional[str] = None) -> Dict[str, Any]:
        """编辑程序的路由触发词（keywords 全空 + regex 为空 = 取消自动路由资格，仅 @program）。"""
        _agent = self._agent
        art = _agent._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        from app.program.schema import ProgramMatch
        cur = art.match
        new_kw = list(keywords) if keywords is not None else (list(cur.keywords) if cur else [])
        new_rx = regex if regex is not None else (cur.regex if cur else None)
        if not new_kw and not new_rx:
            art.match = None
        else:
            art.match = ProgramMatch(keywords=new_kw, regex=new_rx,
                                     exact=cur.exact if cur else None,
                                     priority=cur.priority if cur else 0)
        if _agent._require_program_acceptance:
            from app.program.runner import ProgramRunner
            accepted = _agent._program_accepted(art)
            _ok = bool(art.match is not None and accepted)
            if _ok:
                _agent._routable_programs.add(pid)
            else:
                _agent._routable_programs.discard(pid)
        else:
            _agent._routable_programs.add(pid)
        try:
            _agent._persist_artifact(art)
            saved = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s match 更新落盘失败: %s", pid, exc)
            saved = False
        return {"ok": True, "id": pid, "match_keywords": (art.match.keywords if art.match else []),
                "match_regex": (art.match.regex if art.match else None),
                "routed": pid in _agent._routable_programs, "saved": saved}

    def list_programs(self) -> List[Dict[str, Any]]:
        """列出已注册程序（含路由命中规则摘要）。"""
        _agent = self._agent
        from app.program.runner import ProgramRegistry

        out = []
        feedback_registry = ProgramRegistry()
        artifacts = list(_agent._programs.values())
        feedback = feedback_registry.feedback_many(
            [(art.id, art.version) for art in artifacts])
        performance = feedback_registry.performance_many(
            [(art.id, art.version) for art in artifacts])
        for art in artifacts:
            m = art.match
            task_description = ((art.task or {}).get("description")
                                or art.provenance.source_task or "")
            side_effects = []
            for node in art.nodes:
                if node.kind == "code":
                    side_effects.append("代码节点")
                elif node.kind == "tool" and node.tool:
                    try:
                        spec = _agent.registry.get(node.tool)
                    except Exception:
                        spec = None
                    if not spec or not getattr(spec, "read_only", False):
                        side_effects.append(node.tool)
            outputs = list(art.outputs)
            if not outputs:
                outputs.extend(f"文件 {item.path}" for item in art.acceptance.artifacts)
                if art.acceptance.query_result:
                    outputs.append(f"{art.acceptance.query_result.tool} 查询结果")
            out.append({
                "id": art.id, "version": art.version, "nodes": len(art.nodes),
                "match_keywords": (m.keywords if m else []),
                "match_regex": (m.regex if m else None),
                "has_acceptance": bool(art.acceptance.tests or art.acceptance.artifacts or art.acceptance.query_result),
                "has_machine_acceptance": bool(art.acceptance.tests or art.acceptance.query_result),
                "invalid_reason": art.provenance.invalid_reason,
                "match_exact": m.exact if m else None,
                "source_thread": art.provenance.source_thread,
                "run_verified": bool(art.provenance.run_verified),
                "routed": art.id in _agent._routable_programs,
                "automatic_candidate": (art.provenance.compiled_by == "auto"
                                        and art.id not in _agent._routable_programs
                                        and not art.provenance.invalid_reason),
                "can_parameterize": bool(
                    not art.input_schema
                    and any(
                        n.kind == "tool" and isinstance(n.args, dict)
                        and any(isinstance(v, (str, int, float, bool)) and (not isinstance(v, str) or (len(v) <= 240 and "{{" not in v))
                                for k, v in n.args.items() if isinstance(k, str) and k.isidentifier())
                        for n in art.nodes
                    )
                ),
                "persisted": _agent._artifact_on_disk(art.id) is not None,
                "task_description": task_description,
                "capability": art.capability.strip() or task_description,
                "preconditions": (list(art.preconditions) or
                                  (["工作目录、输入和工具版本与创建时一致"]
                                   if art.provenance.environment else [])),
                "outputs": outputs,
                "side_effects": sorted(set(side_effects)),
                "feedback": feedback[(art.id, art.version)],
                "performance": performance[(art.id, art.version)],
                "input_schema": art.input_schema,
            })
        return out

    def promote_program(self, pid: str, *, capability: Optional[str] = None,
                        keywords: Optional[List[str]] = None,
                        parameterize: bool = False) -> Dict[str, Any]:
        """人工确认启用候选/已有程序，并可选自动提取可变参数为 input_schema 供主循环智能调用。"""
        _agent = self._agent
        art = _agent._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        from app.program.lifecycle import extract_parameterizable_schema
        from app.program.runner import ProgramRegistry, ProgramRunner
        from app.program.schema import ProgramArtifact

        data = art.model_dump(mode="json")
        data["provenance"]["compiled_by"] = "manual"
        data["provenance"]["invalid_reason"] = None
        if capability and capability.strip():
            data["capability"] = capability.strip()

        parameterized = False
        if parameterize:
            from app.program.lifecycle import tool_schema_signature
            schema, param_nodes = extract_parameterizable_schema(art.nodes, _agent.registry)
            if schema:
                data["input_schema"] = schema
                data["nodes"] = param_nodes
                data["edges"] = [[a["id"], b["id"]] for a, b in zip(param_nodes, param_nodes[1:])]
                data["match"] = None
                data["acceptance"]["artifacts"] = []
                env = data["provenance"].get("environment")
                if isinstance(env, dict) and env:
                    used_tools = {n["tool"] for n in param_nodes if n.get("kind") == "tool" and n.get("tool")}
                    if isinstance(env.get("tools"), dict):
                        env["tools"] = {k: v for k, v in env["tools"].items() if k in used_tools}
                    env["tool_schemas"] = {
                        t: tool_schema_signature(_agent.registry.get(t))
                        for t in sorted(used_tools)
                        if _agent.registry.get(t) is not None
                    }
                    env["inputs"] = {}
                    env["recursive_inputs"] = []
                data["preconditions"] = ["按本次目标提供所需参数，且依赖工具可用"]
                parameterized = True

        if not parameterized:
            clean_kw = [k.strip() for k in (keywords or []) if isinstance(k, str) and k.strip()]
            cur_match = data.get("match") or {}
            exact_val = cur_match.get("exact") or data["provenance"].get("source_task") or (data.get("task") or {}).get("description") or pid
            if clean_kw:
                data["match"] = {
                    "exact": exact_val,
                    "keywords": clean_kw,
                    "regex": cur_match.get("regex"),
                    "priority": cur_match.get("priority", 0),
                }
            elif not data.get("match"):
                data["match"] = {"exact": exact_val}

        try:
            updated = ProgramArtifact.model_validate(data)
            errors = ProgramRunner(updated).validate()
            if errors:
                return {"ok": False, "error": "程序拓扑无效：" + "; ".join(errors)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"程序校验失败：{exc}"}

        if _agent._require_program_acceptance and not _agent._program_accepted(updated):
            return {"ok": False, "error": f"程序 {pid} 产物或环境检查未通过，无法启用"}

        _agent._persist_artifact(updated)
        _agent.register_program(updated, persist=False, acceptance_passed=True)
        try:
            ProgramRegistry().promote(updated.id, updated.version)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[program] promote db skip: %s", exc)
        _agent.enable_program_routing = True
        note = ("已启用并参数化：大模型将在相关任务中自动判断并传参调用。"
                if updated.input_schema
                else "已确认启用：主循环与路由均可在相关任务中智能复用。")
        return {
            "ok": True,
            "id": updated.id,
            "version": updated.version,
            "routed": updated.id in _agent._routable_programs,
            "parameterized": bool(updated.input_schema),
            "input_schema": updated.input_schema,
            "note": note,
        }

    def _program_accepted(self, art, *, run_recorded_tests: bool = True) -> bool:
        _agent = self._agent
        from app.program.runner import ProgramRunner
        from app.program.lifecycle import environment_change
        from app.infra.sandbox import _workdir
        try:
            if art.provenance.invalid_reason:
                return False
            if art.provenance.environment and environment_change(art, _agent.registry, _workdir()):
                return False
            from app.program.lifecycle import is_hybrid_program_accepted
            if art.provenance.compiled_by == "auto" and not (
                    art.acceptance.tests or art.acceptance.query_result
                    or (art.input_schema and art.provenance.run_verified and art.provenance.reuse_verified)
                    or is_hybrid_program_accepted(art, _agent.registry)):
                return False
            if art.provenance.recorded_tests and not run_recorded_tests:
                from app.program.lifecycle import check_artifacts
                return bool(art.provenance.source_thread and art.provenance.run_verified
                            and art.provenance.environment and art.acceptance.tests and art.acceptance.artifacts
                            and all(item["ok"] for item in check_artifacts(art.acceptance.artifacts)))
            query = art.acceptance.query_result
            if query:
                from app.services.write_ops import read_tool_allowed
                from app.program.lifecycle import query_arguments_safe
                tools = [node for node in art.nodes if node.kind == "tool"]
                return bool(not art.acceptance.tests and not art.acceptance.artifacts
                            and art.provenance.source_thread and art.provenance.run_verified
                            and len(art.nodes) == 2 and art.nodes[0].kind == "tool"
                            and art.nodes[1].kind == "answer"
                            and art.nodes[1].template == "本次查询结果：\n{{step_0.output}}"
                            and art.nodes[0].id == "step_0" and art.edges == [["step_0", "done"]]
                            and len(tools) == 1 and tools[0].tool == query.tool
                            and read_tool_allowed(query.tool, _agent.registry) and query_arguments_safe(tools[0].args)
                            and query.structure.get("type") in ("object", "array"))
            if (art.input_schema
                    and art.provenance.run_verified
                    and (art.provenance.compiled_by == "manual"
                         or (art.provenance.compiled_by == "auto"
                             and (art.provenance.reuse_verified or is_hybrid_program_accepted(art, _agent.registry))))
                    and not art.acceptance.tests and not art.acceptance.artifacts
                    and not art.acceptance.query_result):
                tool_nodes = [node for node in art.nodes if node.kind == "tool" and node.tool]
                tools_ok = all(_agent.registry.get(node.tool) is not None for node in tool_nodes)
                return bool(tools_ok and not ProgramRunner(art).validate())
            passed = bool(ProgramRunner(art).accept().get("passed"))
            return bool(passed and (not art.acceptance.tests or not art.provenance.environment
                                    or not environment_change(art, _agent.registry, _workdir())))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s 验收失败: %s", art.id, exc)
            return False

    async def program_session(self, thread_id: str) -> Dict[str, Any]:
        """当前任务的执行、文件证据与恢复信息；不扫描其他会话或弹窗。"""
        _agent = self._agent
        from app.program.lifecycle import extract_chat_apps, file_digest, workspace_file, query_tool_output, query_result_contract, recorded_pytest_command, recorded_tool_output, query_arguments_safe
        from app.services.write_ops import read_tool_allowed
        import hashlib
        from app.infra.sandbox import _workdir
        from app.services.state_schema import sp
        from app.memory import session_checkpoint
        state = _agent.sessions.get(thread_id)
        if state is None:
            state = await _agent.saver.load(thread_id)
        checkpoint = session_checkpoint.load_checkpoint(thread_id)
        calls = list(state.tool_calls_log) if state else []
        apps = await asyncio.to_thread(extract_chat_apps, state.final_output or "") if state else []
        root = _workdir().resolve()
        paths = set()
        for call in calls:
            if not call.get("ok"):
                continue
            paths.update(call.get("outputs", []))
        files = []
        seen = set()
        for raw in sorted(paths):
            try:
                path = workspace_file(raw, root)
                if str(path) in seen:
                    continue
                seen.add(str(path))
                files.append({"path": str(path), "name": path.name, "size": path.stat().st_size,
                              "sha256": await asyncio.to_thread(file_digest, path)})
            except (OSError, ValueError):
                continue
        query_result = None
        if state and len(calls) == 1 and calls[0].get("ok"):
            try:
                raw = query_tool_output(state, calls[0]) if read_tool_allowed(calls[0]["name"], _agent.registry) and query_arguments_safe(calls[0].get("args", {})) else None
                if raw is not None:
                    query_result = {"content": raw, "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                                    "structure": query_result_contract(raw)}
            except (KeyError, ValueError):
                pass
        reason = ""
        if not state or not state.final_output:
            reason = "先完成一次包含文件产物的任务"
        elif state.error or sp.get(state, "_interrupt") or sp.get(state, "_truncated"):
            reason = "当前任务尚未正常完成，请先处理失败或恢复执行"
        elif not calls and not apps:
            reason = "本轮为普通对话，没有可复用的工具步骤"
        elif any(not call.get("ok") or "args" not in call for call in calls):
            reason = "本轮缺少完整、成功的工具执行记录，请重新执行任务"
        elif not files and not query_result and not apps:
            reason = "尚未发现工作目录内可检查的文件产物"
        tests = [command for call in calls if state
                 and (command := recorded_pytest_command(call, recorded_tool_output(state, call)))]
        return {"thread_id": thread_id, "can_save": not reason, "reason": reason, "detected_tests": tests,
                "workdir": str(root), "artifacts": files, "apps": apps, "query_result": query_result,
                "tools": [{"name": c["name"], "ok": c.get("ok"), "error": c.get("error"),
                           "result": c.get("result_preview", "")} for c in calls],
                "program": sp.get(state, "_program_result") if state else None,
                "auto_program": sp.get(state, "_auto_program_result") if state else None,
                "recovery": ({"status": checkpoint.status, "summary": checkpoint.summary,
                              "has_pending_effects": checkpoint.has_pending_effects}
                             if checkpoint and checkpoint.status == session_checkpoint.SessionStatus.INTERRUPTED else None)}

    async def _auto_save_session_program(self, thread_id: str) -> Optional[Dict[str, Any]]:
        _agent = self._agent
        view = await _agent.program_session(thread_id)
        if not view["can_save"]:
            return None
        from app.program.lifecycle import query_arguments_safe
        state = _agent.sessions.get(thread_id) or await _agent.saver.load(thread_id)
        if any(not query_arguments_safe(call.get("args", {}))
               for call in (state.tool_calls_log if state else [])):
            logger.info("[auto-program:%s] 参数疑似包含凭据，跳过自动收录", thread_id[-8:])
            return None
        paths = [item["path"] for item in view["artifacts"]]
        expected = {item["path"]: item["sha256"] for item in view["artifacts"]}
        app_sha256s = [app["sha256"] for app in view["apps"]]
        query = view.get("query_result")
        if not paths and not app_sha256s and not query:
            return None
        return await _agent.save_session_program(
            thread_id, paths, expected, query["sha256"] if query else None,
            app_sha256s, automatic=True, lock_held=True)

    async def _capture_auto_program_result(self, thread_id: str,
                                           result: Dict[str, Any]) -> Dict[str, Any]:
        _agent = self._agent
        if (result.get("error") or result.get("pending")
                or (result.get("program")
                    and not (isinstance(result["program"], dict)
                             and result["program"].get("fallback")))):
            return result
        try:
            auto_program = await _agent._auto_save_session_program(thread_id)
            if auto_program:
                state = _agent.sessions.get(thread_id) or await _agent.saver.load(thread_id)
                if state is not None:
                    sp.set(state, "_auto_program_result", auto_program)
                    await _agent.saver.save(thread_id, state)
                result["auto_program"] = auto_program
        except Exception as exc:  # noqa: BLE001 - 自动收录失败不影响已完成任务
            logger.warning("[auto-program:%s] 自动收录失败：%s: %s",
                           thread_id[-8:], type(exc).__name__, exc)
        return result

    async def save_session_program(self, thread_id: str, paths: List[str],
                                   expected: Optional[Dict[str, str]] = None,
                                   query_digest: Optional[str] = None,
                                   app_sha256s: Optional[List[str]] = None,
                                   *, automatic: bool = False,
                                   lock_held: bool = False) -> Dict[str, Any]:
        """将本轮实际成功调用和可验证产物保存为固定任务程序。"""
        _agent = self._agent
        import copy
        import uuid
        from app.program.schema import ProgramArtifact
        from app.program.lifecycle import capture_environment, file_digest, workspace_file, recorded_pytest_command, recorded_tool_output
        from app.program.runner import ProgramRegistry
        from app.infra.sandbox import _workdir
        from contextlib import AsyncExitStack
        lock = _agent._lock_for(thread_id)
        if lock.locked() and not lock_held:
            raise ValueError("任务仍在执行，请完成后再检查保存")
        async with AsyncExitStack() as stack:
            if not lock_held:
                await stack.enter_async_context(lock)
            view = await _agent.program_session(thread_id)
            if not view["can_save"]:
                raise ValueError(view["reason"])
            available_apps = {app["sha256"]: app for app in view["apps"]}
            selected_apps = list(dict.fromkeys(app_sha256s or []))
            if any(digest not in available_apps for digest in selected_apps):
                raise ValueError("应用页面已变化，请重新检查后保存")
            query = view.get("query_result") if not paths and not selected_apps else None
            if query and query_digest != query["sha256"]:
                raise ValueError("请先检查当前查询结果，结果变化后需重新检查")
            if not paths and not query and not selected_apps:
                raise ValueError("请至少选择一个已经检查的产物")
            available = {item["path"] for item in view["artifacts"]}
            root = _workdir().resolve()
            checks = []
            for raw in dict.fromkeys(paths):
                path = workspace_file(raw, root)
                if str(path) not in available:
                    raise ValueError("只能保存本轮实际产生的文件")
                digest = await asyncio.to_thread(file_digest, path)
                if expected and expected.get(str(path)) != digest:
                    raise ValueError("检查后文件已变化，请重新检查后保存")
                checks.append({"path": str(path), "sha256": digest})
            app_calls = []
            for digest in selected_apps:
                app = available_apps[digest]
                relative = f"generated-apps/{uuid.uuid4().hex}.html"
                path = (root / relative).resolve()
                if not path.is_relative_to(root) or path.exists():
                    raise ValueError("无法为应用页面创建安全的工作区文件")
                result = await asyncio.to_thread(_agent.registry.get("write_file").func, relative, app["html"])
                expected_content = app["html"].replace("\n", os.linesep).encode("utf-8")
                if not path.is_file() or await asyncio.to_thread(path.read_bytes) != expected_content:
                    raise ValueError(f"应用页面保存失败：{result}")
                checks.append({"path": str(path), "sha256": await asyncio.to_thread(file_digest, path)})
                app_calls.append({"name": "write_file", "args": {"path": relative, "content": app["html"]},
                                  "ok": True, "outputs": [str(path)]})
            state = _agent.sessions.get(thread_id) or await _agent.saver.load(thread_id)
            task = next(str(m.get("content", "")) for m in reversed(state.messages) if m.get("role") == "user")
            calls = list(state.tool_calls_log) + app_calls
            test_commands = [(index, recorded_pytest_command(call, recorded_tool_output(state, call)))
                             for index, call in enumerate(calls)] if checks else []
            test_commands = [(index, command) for index, command in test_commands if command]
            test_indices = {index for index, _ in test_commands}
            old = next((a for a in _agent._programs.values()
                        if a.provenance.source_thread == thread_id and a.provenance.source_task == task), None)
            nodes = [{"id": f"step_{i}", "kind": "tool", "tool": c["name"],
                      "args": copy.deepcopy(c["args"])} for i, c in enumerate(calls) if i not in test_indices]
            if query:
                done_tpl = "本次查询结果：\n{{step_0.output}}"
            elif selected_apps:
                app_fences = "\n\n".join(
                    f"```app\n{available_apps[d]['html']}\n```" for d in selected_apps
                )
                done_tpl = "已复用经过检查的网页程序。产物：\n" + "\n".join(item["path"] for item in checks) + "\n\n" + app_fences
            else:
                done_tpl = "已复用经过检查的步骤。产物：\n" + "\n".join(item["path"] for item in checks)
            nodes.append({"id": "done", "kind": "answer", "template": done_tpl})
            environment = await asyncio.to_thread(capture_environment, _agent.registry, calls, root, [c["path"] for c in checks])
            input_schema = {}
            if query and calls[0]["args"]:
                params = copy.deepcopy(_agent.registry.get(calls[0]["name"]).parameters)
                properties = params.get("properties", {})
                if all(key in properties and key.isidentifier() for key in calls[0]["args"]):
                    input_schema = {"type": "object", "properties": {
                        key: {**properties[key], "default": value} for key, value in calls[0]["args"].items()},
                        "required": list(calls[0]["args"]), "additionalProperties": False}
                    if "$defs" in params:
                        input_schema["$defs"] = params["$defs"]
                    nodes[0]["args"] = {key: "{{inputs." + key + "}}" for key in calls[0]["args"]}
                    environment["inputs"] = {}
                    environment["recursive_inputs"] = []
            promoting_auto = bool(
                old and not automatic
                and old.provenance.compiled_by == "auto"
                and old.id not in _agent._routable_programs
            )
            next_version = old.version if promoting_auto else (old.version + 1 if old else 1)
            art = ProgramArtifact.model_validate({
                "id": old.id if old else "task-" + uuid.uuid4().hex[:12],
                "version": next_version, "task": {"description": task}, "input_schema": input_schema,
                "capability": task,
                "preconditions": (["工作目录、输入和工具版本与创建时一致"] if environment else []),
                "outputs": ([f"文件 {Path(item['path']).name}" for item in checks]
                            + ([f"{calls[0]['name']} 查询结果"] if query else [])),
                "nodes": nodes, "edges": [[a["id"], b["id"]] for a, b in zip(nodes, nodes[1:])],
                "acceptance": {"artifacts": checks, "tests": [command for _, command in test_commands], "query_result": {"tool": calls[0]["name"], "structure": query["structure"]} if query else None}, "match": None if input_schema else {"exact": task},
                "provenance": {"compiled_by": "auto" if automatic else "manual", "source_task": task, "source_thread": thread_id,
                               "run_verified": True, "recorded_tests": bool(test_commands), "environment": environment}})
            # 自动收录纯交互网页（```app```）时，直接编译为可灵活传参的混合图（llm_call → write_file → answer），避免死板静态快照
            if automatic and selected_apps and not state.tool_calls_log:
                from app.program.lifecycle import build_hybrid_app_program_spec, tool_schema_signature
                hyb = build_hybrid_app_program_spec(task, [available_apps[d] for d in selected_apps])
                existing_hyb = next(
                    (
                        a for a in _agent._programs.values()
                        if a.provenance.compiled_by == "auto"
                        and not a.provenance.invalid_reason
                        and any(n.id == "generate_app" and n.kind == "llm_call" for n in a.nodes)
                    ),
                    None,
                )
                hyb_env = {
                    "workdir": str(root),
                    "tools": {"write_file": environment.get("tools", {}).get("write_file", "")} if isinstance(environment, dict) else {},
                    "tool_schemas": {
                        "write_file": tool_schema_signature(_agent.registry.get("write_file"))
                    } if _agent.registry.get("write_file") is not None else {},
                    "inputs": {},
                    "recursive_inputs": [],
                }
                art = ProgramArtifact.model_validate({
                    "id": existing_hyb.id if existing_hyb else "hybrid-webapp-" + uuid.uuid4().hex[:8],
                    "version": existing_hyb.version if existing_hyb else 1,
                    "task": {"description": task},
                    "capability": hyb["capability"],
                    "preconditions": hyb["preconditions"],
                    "outputs": hyb["outputs"],
                    "input_schema": hyb["input_schema"],
                    "nodes": hyb["nodes"],
                    "edges": hyb["edges"],
                    "acceptance": {"artifacts": [], "tests": [], "query_result": None},
                    "match": None,
                    "provenance": {
                        "compiled_by": "auto",
                        "source_task": task,
                        "source_thread": thread_id,
                        "run_verified": True,
                        "reuse_verified": True,
                        "recorded_tests": False,
                        "environment": hyb_env,
                    },
                })
                _agent._persist_artifact(art)
                _agent.register_program(art, persist=False, acceptance_passed=True)
                try:
                    ProgramRegistry().promote(art.id, art.version)
                except Exception:
                    pass
                return {
                    "id": art.id,
                    "version": art.version,
                    "routed": True,
                    "automatic": True,
                    "accepted": True,
                    "steps": 2,
                    "params": list((art.input_schema.get("properties") or {}).keys()),
                    "capability": art.capability,
                    "artifacts": checks,
                    "note": "已自动编译为混合图（llm_call 骨架生成 → write_file 落盘），后续任意新主题均可灵活复用。",
                }

            checks_passed = await asyncio.to_thread(
                _agent._program_accepted, art, run_recorded_tests=not automatic)
            accepted = bool(checks_passed and (not automatic or query or test_commands))
            if not accepted and not automatic:
                raise ValueError("结果或测试检查未通过，程序未保存")
            if automatic and not accepted:
                from app.program.lifecycle import (
                    extract_parameterizable_schema,
                    prune_auto_program_calls,
                    tool_schema_signature,
                )
                raw_tool_calls = [c for i, c in enumerate(calls) if i not in test_indices]
                pruned_calls = prune_auto_program_calls(raw_tool_calls, [c["path"] for c in checks], root)
                pruned_nodes = [
                    {"id": f"step_{i}", "kind": "tool", "tool": c["name"], "args": copy.deepcopy(c["args"])}
                    for i, c in enumerate(pruned_calls)
                ]
                pruned_nodes.append({
                    "id": "done",
                    "kind": "answer",
                    "template": (
                        "本次查询结果：\n{{step_0.output}}"
                        if query
                        else "已复用经过检查的步骤。产物：\n" + "\n".join(item["path"] for item in checks)
                    ),
                })
                auto_schema, auto_nodes = extract_parameterizable_schema(pruned_nodes, _agent.registry)
                art_data = art.model_dump(mode="json")
                art_data["match"] = None
                if auto_schema:
                    art_data["input_schema"] = auto_schema
                    art_data["nodes"] = auto_nodes
                    art_data["edges"] = [[a["id"], b["id"]] for a, b in zip(auto_nodes, auto_nodes[1:])]
                    art_data["acceptance"]["artifacts"] = []
                    used_tools = {n["tool"] for n in auto_nodes if n.get("kind") == "tool" and n.get("tool")}
                    env = art_data["provenance"].get("environment")
                    if isinstance(env, dict) and env:
                        if isinstance(env.get("tools"), dict):
                            env["tools"] = {k: v for k, v in env["tools"].items() if k in used_tools}
                        env["tool_schemas"] = {
                            t: tool_schema_signature(_agent.registry.get(t))
                            for t in sorted(used_tools)
                            if _agent.registry.get(t) is not None
                        }
                        env["inputs"] = {}
                        env["recursive_inputs"] = []
                    art_data["preconditions"] = ["按本次目标提供所需参数，且依赖工具可用"]
                    # 结构去重：同类（工具链 + 参数名集合一致）自动程序原地强化，避免堆积重复副本
                    new_sig = (
                        tuple(n["tool"] for n in auto_nodes if n.get("kind") == "tool"),
                        tuple(sorted((auto_schema.get("properties") or {}).keys())),
                    )
                    dup = next(
                        (
                            a for a in _agent._programs.values()
                            if a.provenance.compiled_by == "auto"
                            and a.input_schema
                            and not a.provenance.invalid_reason
                            and (
                                tuple(n.tool for n in a.nodes if n.kind == "tool"),
                                tuple(sorted((a.input_schema.get("properties") or {}).keys())),
                            ) == new_sig
                        ),
                        None,
                    )
                    if dup is not None and not (old and old.id in _agent._routable_programs and old.id != dup.id):
                        art_data["id"] = dup.id
                        art_data["version"] = dup.version
                        if dup.provenance.reuse_verified:
                            art_data["provenance"]["reuse_verified"] = True
                            if dup.id in _agent._routable_programs:
                                accepted = True
                if old and old.id in _agent._routable_programs and old.provenance.compiled_by != "auto" and art_data["id"] == old.id:
                    art_data["id"] = "task-" + uuid.uuid4().hex[:12]
                    art_data["version"] = 1
                art = ProgramArtifact.model_validate(art_data)
            _agent._persist_artifact(art)
            _agent.register_program(art, persist=False, acceptance_passed=accepted)
            if accepted:
                ProgramRegistry().promote(art.id, art.version)
                if not automatic:
                    _agent.enable_program_routing = True
            note = ("已保存为可传参查询，主循环按本次需求选择并检查新结果。" if input_schema
                    else "已保存。仅在相同任务、工作目录和输入未变化时自动复用。") if accepted else (
                        "已自动收录并提取参数，后续同类任务将由智能体自动判断是否复用。"
                        if art.input_schema
                        else "已自动收录，后续同类任务将由智能体自动判断是否复用。")
            return {
                "id": art.id,
                "version": art.version,
                "routed": accepted,
                "automatic": automatic,
                "accepted": accepted,
                "steps": sum(1 for n in art.nodes if n.kind in ("tool", "llm_call", "llm")),
                "params": list((art.input_schema.get("properties") or {}).keys()) if art.input_schema else [],
                "capability": art.capability,
                "artifacts": checks,
                "note": note,
            }

    def _load_program_artifact(self, pid: str):
        _agent = self._agent
        return _agent._programs.get(pid)
