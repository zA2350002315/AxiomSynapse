"""program_mixin.py — 程序管理、编译、执行、摊销相关方法。

从 agent_engine.py 拆分，包含 27 个方法：
- 程序注册/注销/启用/禁用
- 程序扫描/持久化/加载
- 程序路由/执行/编译
- 程序摊销/生产/验证
- 自动编译检测
"""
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



class ProgramMixin:
    """程序管理相关方法的 mixin 类。

    与 ToolAgent 主类组合使用，通过 self 访问主类的所有属性和方法。
    """

    def set_program_routing(self, on: bool) -> bool:
        """运行时切换路由前置（即时生效，无需重启）。"""
        self.enable_program_routing = bool(on)
        return self.enable_program_routing

    def register_program(self, source, *, verified_ok: bool = False,
                         persist: bool = True, acceptance_passed: Optional[bool] = None) -> str:
        """注册一个程序（供路由匹配）。source 可为：
        - dict：工件 JSON
        - str/Path：工件 JSON 文件路径
        - ProgramArtifact 实例
        返回程序 id。同时落 ProgramRegistry 状态（best-effort）。

        ``verified_ok=True`` 只记录程序曾成功执行。自动路由还须通过明确的验收测试
        或实际文件检查，不能仅凭回复非空取得复用资格。

        持久化：注册前落盘 ``programs/<id>.json``（重启 scan 恢复的持久层）；
        仅扫描本目录中的文件时不重复写。
        重启后 scan 重新检查验收与环境，保留程序的下线状态。
        """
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
        from app.safe_paths import child_path
        child_path(Path.cwd(), art.id)
        local_snapshot = _from_file and Path(source).resolve() == (self._programs_dir() / f"{art.id}.json").resolve()
        errors = ProgramRunner(art).validate()
        if errors:
            raise ValueError("程序拓扑无效：" + "; ".join(errors))
        if verified_ok:
            # 运行期真跑验证是「发生过的事实」，固化进工件持久层供重启后重放判断
            art.provenance.run_verified = True
        if persist and (not _from_file or Path(source).resolve() !=
                        (self._programs_dir() / f"{art.id}.json").resolve()):
            self._persist_artifact(art)
        self._programs[art.id] = art
        # —— 验收门（Gap 3）：自动路由只放行「过确定性验收」的程序——无测试声明或
        # 验收未过一律仅登记不路由（fail-closed，毒回路防护通电）。信号源是测试通过
        # 与否，不是模型自述（与已砍的 distill 回流相反）。显式 @program <id> 直呼
        # 不受限（用户明确意图，且运行失败有 recompile 自愈兜底）。
        if self._require_program_acceptance:
            _ok = self._program_accepted(art, run_recorded_tests=not local_snapshot) if acceptance_passed is None else acceptance_passed
            if _ok:
                self._routable_programs.add(art.id)
            else:
                self._routable_programs.discard(art.id)
                logger.warning(
                    "[program] %s 未过验收门（无测试或未通过），仅登记不参与自动路由", art.id)
            try:
                ProgramRegistry().register(art, acceptance_passed=1 if _ok else 0)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        else:
            self._routable_programs.add(art.id)
            try:
                ProgramRegistry().register(art)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        # —— 同步登记处「已下线」状态到路由池（用户曾 deprecate 的重注册后仍不自动路由）
        self._apply_registry_deprecations()
        logger.info("[program] 已注册程序 %s (v%s, 节点 %d)", art.id, art.version, len(art.nodes))
        return art.id

    def scan_programs_dir(self, directory: Optional[Union[str, Path]] = None) -> int:
        """启动时扫描程序目录并逐个注册（重启不丢注册表：count 不再归零）。

        默认 ``<仓库根>/programs``；可用 ``SA_PROGRAMS_DIR`` 覆盖。验收门照跑
        （每个工件走 register_program 的 fail-closed 语义：无测试/未过仅登记不路由），
        单文件损坏/验收异常跳过并告警，不阻断其余程序与引擎启动。
        扫描完成后同步登记处「已下线」状态（DB status=deprecated 的不进自动路由池）。
        """
        base = Path(directory or os.environ.get("SA_PROGRAMS_DIR")
                    or self._programs_dir())
        if not base.is_dir():
            logger.info("[program] 程序目录不存在，跳过扫描: %s", base)
            return 0
        n = 0
        for p in sorted(base.glob("*.json")):
            try:
                self.register_program(p)
                n += 1
            except Exception as exc:  # noqa: BLE001 - 单工件失败不阻断启动
                logger.warning("[program] 启动注册失败（跳过）: %s → %s: %s", p.name, type(exc).__name__, exc)
        if n:
            logger.info("[program] 启动扫描注册 %d 个程序（共 %d 在册）", n, len(self._programs))
        return n

    # ---------- 程序管理（持久化 / 删除 / 下线恢复 / 编辑触发词） ----------

    def _programs_dir(self) -> Path:
        """程序工件持久层目录（落盘 / 启动扫描共用同一基准）。"""
        return Path(os.environ.get("SA_PROGRAMS_DIR")
                    or (Path(__file__).resolve().parents[1] / "programs"))

    def _persist_artifact(self, art) -> Path:
        """把工件写盘为 ``programs/<id>.json``（幂等覆盖，重启恢复的持久层）。"""
        d = self._programs_dir()
        d.mkdir(parents=True, exist_ok=True)
        from app.safe_paths import child_path
        p = child_path(d, f"{art.id}.json")
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(art.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return p

    def _artifact_on_disk(self, pid: str) -> Optional[Path]:
        from app.safe_paths import child_path
        p = child_path(self._programs_dir(), f"{pid}.json")
        return p if p.is_file() else None

    def _apply_registry_deprecations(self) -> None:
        """把登记处 DB 里已下线（status=deprecated）的程序移出自动路由池。

        重启 scan 恢复后调用：保证用户曾「下线」的程序不因重新注册而复活路由。
        """
        try:
            from app.program.runner import ProgramRegistry
            rows = ProgramRegistry().list()
            for r in rows:
                current = self._programs.get(r.get("id"))
                if (r.get("status") == "deprecated" and current
                        and r.get("version") == current.version):
                    self._routable_programs.discard(r["id"])
        except Exception as exc:  # noqa: BLE001 - 状态库不可用不影响路由
            logger.debug("[program] deprecations sync skip: %s", exc)

    def unregister_program(self, pid: str) -> Dict[str, Any]:
        """彻底删除一个程序：内存注册表 + DB 登记处 + 磁盘工件文件三清。"""
        existed = pid in self._programs or pid in self._routable_programs
        self._programs.pop(pid, None)
        self._routable_programs.discard(pid)
        try:
            from app.program.runner import ProgramRegistry
            ProgramRegistry().delete(pid)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[program] registry delete skip: %s", exc)
        removed_file = None
        try:
            fp = self._artifact_on_disk(pid)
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
        """下线/恢复单个程序：控制是否参与自动路由（注册保留，@program 显式直呼不受限）。

        - 下线：移出自动路由池 + DB 置 deprecated（重启后由 register 的状态保留语义
          + _apply_registry_deprecations 继续保持下线）。
        - 恢复：重新通过验收门和环境检查后进池 + DB 置 active。
        """
        art = self._programs.get(pid)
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
            if not self._require_program_acceptance:
                ok = True
            else:
                ok = self._program_accepted(art)
            if ok:
                self._routable_programs.add(pid)
                self._persist_artifact(art)
            else:
                art.provenance.invalid_reason = previous_reason
                return {"ok": False, "error": f"程序 {pid} 未通过机器验收或环境检查，请补充可验证的验收条件后重试"}
            if reg:
                reg.promote(pid, art.version)
            note = "已恢复自动路由"
        else:
            self._routable_programs.discard(pid)
            if reg:
                reg.deprecate(pid, art.version)
            note = "已下线（保留注册，仅不再自动路由；@program 显式直呼仍可用）"
        return {"ok": True, "id": pid, "routed": pid in self._routable_programs, "note": note}

    def update_program_match(self, pid: str, *, keywords: Optional[List[str]] = None,
                             regex: Optional[str] = None) -> Dict[str, Any]:
        """编辑程序的路由触发词（keywords 全空 + regex 为空 = 取消自动路由资格，仅 @program）。

        改完写回内存工件并落盘，路由池归属按「是否有任何触发规则」同步。
        """
        art = self._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        from app.program.schema import ProgramMatch
        cur = art.match
        new_kw = list(keywords) if keywords is not None else (list(cur.keywords) if cur else [])
        new_rx = regex if regex is not None else (cur.regex if cur else None)
        # 触发词全部清空 + 无正则 → 取消 match（仅 @program 可触发）
        if not new_kw and not new_rx:
            art.match = None
        else:
            art.match = ProgramMatch(keywords=new_kw, regex=new_rx,
                                     exact=cur.exact if cur else None,
                                     priority=cur.priority if cur else 0)
        # —— 重新判定路由资格（与 register_program 同款，避免双写判定）——
        if self._require_program_acceptance:
            # 有触发规则 + 曾过验收/真跑验证 才保留自动路由资格
            from app.program.runner import ProgramRunner
            accepted = self._program_accepted(art)
            _ok = bool(art.match is not None and accepted)
            if _ok:
                self._routable_programs.add(pid)
            else:
                self._routable_programs.discard(pid)
        else:
            self._routable_programs.add(pid)
        try:
            self._persist_artifact(art)
            saved = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s match 更新落盘失败: %s", pid, exc)
            saved = False
        return {"ok": True, "id": pid, "match_keywords": (art.match.keywords if art.match else []),
                "match_regex": (art.match.regex if art.match else None),
                "routed": pid in self._routable_programs, "saved": saved}

    def list_programs(self) -> List[Dict[str, Any]]:
        """列出已注册程序（含路由命中规则摘要）。"""
        from app.program.runner import ProgramRegistry

        out = []
        feedback_registry = ProgramRegistry()
        artifacts = list(self._programs.values())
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
                        spec = self.registry.get(node.tool)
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
                "routed": art.id in self._routable_programs,
                "automatic_candidate": (art.provenance.compiled_by == "auto"
                                        and art.id not in self._routable_programs),
                "persisted": self._artifact_on_disk(art.id) is not None,
                # 基线任务文案（供前端跑默认 loop 基线 / 展示卡片用）：
                # 优先取 task.description，回落 provenance.source_task（作者化原话）。
                # 此前前端硬编码「记忆体检」——注册第二个程序后基线会跑错任务。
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

    def _program_accepted(self, art, *, run_recorded_tests: bool = True) -> bool:
        from app.program.runner import ProgramRunner
        from app.program.lifecycle import environment_change
        from app.sandbox import _workdir
        try:
            if art.provenance.invalid_reason:
                return False
            if art.provenance.environment and environment_change(art, self.registry, _workdir()):
                return False
            if art.provenance.compiled_by == "auto" and not (
                    art.acceptance.tests or art.acceptance.query_result):
                return False
            if art.provenance.recorded_tests and not run_recorded_tests:
                from app.program.lifecycle import check_artifacts
                return bool(art.provenance.source_thread and art.provenance.run_verified
                            and art.provenance.environment and art.acceptance.tests and art.acceptance.artifacts
                            and all(item["ok"] for item in check_artifacts(art.acceptance.artifacts)))
            query = art.acceptance.query_result
            if query:
                from app.durable_execution.runtime import read_tool_allowed
                from app.program.lifecycle import query_arguments_safe
                tools = [node for node in art.nodes if node.kind == "tool"]
                return bool(not art.acceptance.tests and not art.acceptance.artifacts
                            and art.provenance.source_thread and art.provenance.run_verified
                            and len(art.nodes) == 2 and art.nodes[0].kind == "tool"
                            and art.nodes[1].kind == "answer"
                            and art.nodes[1].template == "本次查询结果：\n{{step_0.output}}"
                            and art.nodes[0].id == "step_0" and art.edges == [["step_0", "done"]]
                            and len(tools) == 1 and tools[0].tool == query.tool
                            and read_tool_allowed(query.tool, self.registry) and query_arguments_safe(tools[0].args)
                            and query.structure.get("type") in ("object", "array"))
            passed = bool(ProgramRunner(art).accept().get("passed"))
            return bool(passed and (not art.acceptance.tests or not art.provenance.environment
                                    or not environment_change(art, self.registry, _workdir())))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s 验收失败: %s", art.id, exc)
            return False

    async def program_session(self, thread_id: str) -> Dict[str, Any]:
        """当前任务的执行、文件证据与恢复信息；不扫描其他会话或弹窗。"""
        from app.program.lifecycle import extract_chat_apps, file_digest, workspace_file, query_tool_output, query_result_contract, recorded_pytest_command, recorded_tool_output, query_arguments_safe
        from app.durable_execution.runtime import read_tool_allowed
        import hashlib
        from app.sandbox import _workdir
        from app.state_schema import sp
        from app import session_checkpoint
        state = self.sessions.get(thread_id)
        if state is None:
            state = await self.saver.load(thread_id)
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
                raw = query_tool_output(state, calls[0]) if read_tool_allowed(calls[0]["name"], self.registry) and query_arguments_safe(calls[0].get("args", {})) else None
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
        view = await self.program_session(thread_id)
        if not view["can_save"]:
            return None
        from app.program.lifecycle import query_arguments_safe
        state = self.sessions.get(thread_id) or await self.saver.load(thread_id)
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
        return await self.save_session_program(
            thread_id, paths, expected, query["sha256"] if query else None,
            app_sha256s, automatic=True, lock_held=True)

    async def _capture_auto_program_result(self, thread_id: str,
                                           result: Dict[str, Any]) -> Dict[str, Any]:
        if (result.get("error") or result.get("pending")
                or (result.get("program")
                    and not (isinstance(result["program"], dict)
                             and result["program"].get("fallback")))):
            return result
        try:
            auto_program = await self._auto_save_session_program(thread_id)
            if auto_program:
                state = self.sessions.get(thread_id) or await self.saver.load(thread_id)
                if state is not None:
                    sp.set(state, "_auto_program_result", auto_program)
                    await self.saver.save(thread_id, state)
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
        import copy
        import uuid
        from app.program.schema import ProgramArtifact
        from app.program.lifecycle import capture_environment, file_digest, workspace_file, recorded_pytest_command, recorded_tool_output
        from app.program.runner import ProgramRegistry
        from app.sandbox import _workdir
        from contextlib import AsyncExitStack
        lock = self._lock_for(thread_id)
        if lock.locked() and not lock_held:
            raise ValueError("任务仍在执行，请完成后再检查保存")
        async with AsyncExitStack() as stack:
            if not lock_held:
                await stack.enter_async_context(lock)
            view = await self.program_session(thread_id)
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
                result = await asyncio.to_thread(self.registry.get("write_file").func, relative, app["html"])
                expected_content = app["html"].replace("\n", os.linesep).encode("utf-8")
                if not path.is_file() or await asyncio.to_thread(path.read_bytes) != expected_content:
                    raise ValueError(f"应用页面保存失败：{result}")
                checks.append({"path": str(path), "sha256": await asyncio.to_thread(file_digest, path)})
                app_calls.append({"name": "write_file", "args": {"path": relative, "content": app["html"]},
                                  "ok": True, "outputs": [str(path)]})
            state = self.sessions.get(thread_id) or await self.saver.load(thread_id)
            task = next(str(m.get("content", "")) for m in reversed(state.messages) if m.get("role") == "user")
            calls = list(state.tool_calls_log) + app_calls
            test_commands = [(index, recorded_pytest_command(call, recorded_tool_output(state, call)))
                             for index, call in enumerate(calls)] if checks else []
            test_commands = [(index, command) for index, command in test_commands if command]
            test_indices = {index for index, _ in test_commands}
            old = next((a for a in self._programs.values()
                        if a.provenance.source_thread == thread_id and a.provenance.source_task == task), None)
            nodes = [{"id": f"step_{i}", "kind": "tool", "tool": c["name"],
                      "args": copy.deepcopy(c["args"])} for i, c in enumerate(calls) if i not in test_indices]
            nodes.append({"id": "done", "kind": "answer", "template": "本次查询结果：\n{{step_0.output}}" if query else "已复用经过检查的步骤。产物：\n" + "\n".join(item["path"] for item in checks)})
            environment = await asyncio.to_thread(capture_environment, self.registry, calls, root, [c["path"] for c in checks])
            input_schema = {}
            if query and calls[0]["args"]:
                # Only read-only queries have value-independent acceptance evidence.
                params = copy.deepcopy(self.registry.get(calls[0]["name"]).parameters)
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
            art = ProgramArtifact.model_validate({
                "id": old.id if old else "task-" + uuid.uuid4().hex[:12],
                "version": old.version + 1 if old else 1, "task": {"description": task}, "input_schema": input_schema,
                "capability": task,
                "preconditions": (["工作目录、输入和工具版本与创建时一致"] if environment else []),
                "outputs": ([f"文件 {Path(item['path']).name}" for item in checks]
                            + ([f"{calls[0]['name']} 查询结果"] if query else [])),
                "nodes": nodes, "edges": [[a["id"], b["id"]] for a, b in zip(nodes, nodes[1:])],
                "acceptance": {"artifacts": checks, "tests": [command for _, command in test_commands], "query_result": {"tool": calls[0]["name"], "structure": query["structure"]} if query else None}, "match": None if input_schema else {"exact": task},
                "provenance": {"compiled_by": "auto" if automatic else "manual", "source_task": task, "source_thread": thread_id,
                               "run_verified": True, "recorded_tests": bool(test_commands), "environment": environment}})
            checks_passed = await asyncio.to_thread(
                self._program_accepted, art, run_recorded_tests=not automatic)
            accepted = bool(checks_passed and (not automatic or query or test_commands))
            if not accepted and not automatic:
                raise ValueError("结果或测试检查未通过，程序未保存")
            if automatic and not accepted:
                art.match = None
                if old and old.id in self._routable_programs:
                    art = art.model_copy(update={"id": "task-" + uuid.uuid4().hex[:12], "version": 1})
            self._persist_artifact(art)
            self.register_program(art, persist=False, acceptance_passed=accepted)
            if accepted:
                ProgramRegistry().promote(art.id, art.version)
                if not automatic:
                    self.enable_program_routing = True
            note = ("已保存为可传参查询，主循环按本次需求选择并检查新结果。" if input_schema
                    else "已保存。仅在相同任务、工作目录和输入未变化时自动复用。") if accepted else (
                        "已自动收录为候选；缺少通过的机器验收，暂不参与自动路由。")
            return {"id": art.id, "version": art.version, "routed": accepted,
                    "automatic": automatic, "accepted": accepted,
                    "artifacts": checks, "note": note}

    def _load_program_artifact(self, pid: str):
        return self._programs.get(pid)

    def _record_program_result(self, thread_id: str, result: dict, info: dict) -> dict:
        from app.state_schema import sp
        from app import session_io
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
        state = self.sessions.get(thread_id)
        if state is not None:
            sp.set(state, "_program_result", info)
            from app import session_checkpoint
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
                    self._memory.feedback(memory_id, 0.5 if passed else -1.0)
                self._memory.add_scene(thread_id, "程序验收通过" if passed else "程序验收未通过")
                sp.set(state, "_acceptance_feedback_done", True)
            from app.graph_runtime.recovery import execution_summary
            result["execution"] = execution_summary(state)
            session_io.persist_session(self, thread_id, state)
        return result

    def _invalidate_program(self, art, reason: str) -> None:
        current = self._programs.get(art.id)
        if current is None or current != art:
            return  # A paused run must not disable or overwrite a replacement definition.
        art = current
        art.provenance.invalid_reason = reason
        self.set_program_enabled(art.id, False)
        self._persist_artifact(art)

    async def _verify_program_run(self, pid: str, thread_id: str, result: dict, art=None) -> dict:
        """The same business acceptance applies after direct execution, approval and recovery."""
        if result.get("pending"):
            return result
        from app.state_schema import sp
        from app.program.schema import ProgramArtifact
        from app.program.runner import ProgramRunner
        state = self.sessions.get(thread_id)
        if art is None:
            snapshot = sp.get(state, "_program_artifact") if state is not None else None
            art = ProgramArtifact.model_validate(snapshot) if snapshot else self._load_program_artifact(pid)
        failure = self._program_run_failed(result, thread_id)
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
                from app.sandbox import _workdir
                changed = await asyncio.to_thread(environment_change, art, self.registry, _workdir())
                if changed:
                    failure = f"测试期间执行环境发生变化：{changed}"
        if failure:
            if art is not None and not art.input_schema:
                self._invalidate_program(art, failure)
            result["error"] = failure
        elif report is None:
            return result
        return self._record_program_result(thread_id, result, {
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
        if not self._programs:
            return None
        from app.program.router import ProgramRouter
        msg = (message or "").strip()
        if msg.startswith("@program "):
            _tail = msg[len("@program "):].strip()
            return _tail.split()[0] if _tail else None
        if self._require_program_acceptance:
            _pool = [self._programs[p] for p in self._routable_programs
                     if p in self._programs]
            if not _pool:
                return None
            return ProgramRouter.match(message, _pool)
        return ProgramRouter.decide(message, self._programs.values())

    async def run_program(self, pid: str, thread_id: str, user_message: str,
                          model: Optional[str] = None, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """显式运行某个程序（绕过路由，直接走编译路径）。"""
        async with self._lock_for(thread_id):
            return await self._exec_program(pid, thread_id, user_message, model=model, arguments=arguments,
                                            explicit=True)

    async def _exec_program(self, pid: str, thread_id: str, user_message: str,
                            model: Optional[str] = None,
                            max_recompiles: int = 1, arguments: Optional[Dict[str, Any]] = None,
                            explicit: bool = False) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            result = await self._exec_program_inner(
                pid, thread_id, user_message, model=model,
                max_recompiles=max_recompiles, arguments=arguments, explicit=explicit)
        except Exception:
            artifact = self._programs.get(pid)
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
        artifact = self._programs.get(pid)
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
        art = self._load_program_artifact(pid)
        if art is None:
            if explicit:
                return {"error": f"程序 {pid} 未注册"}
            logger.info("[program-route:%s] 程序 %s 未注册，回退默认 loop", thread_id[-8:], pid)
            return await self._run_impl(thread_id, user_message, model=model)
        if art.provenance.source_thread:
            changed = art.provenance.invalid_reason or await asyncio.to_thread(self._check_program_rot, art)
            if changed:
                self._invalidate_program(art, changed)
                info = {"id": pid, "version": art.version, "status": "invalidated",
                        "reason": changed, "reused": False}
                if explicit or user_message.strip().startswith("@program "):
                    return self._record_program_result(thread_id, {"error": changed, "reply": ""}, info)
                result = await self._run_impl(thread_id, user_message, model=model)
                info["fallback"] = True
                return self._record_program_result(thread_id, result, info)
        # 并发防护（2026-09-11 重构）：物化改为构建**局部图**并经参数显式传给
        # _run_impl，不再改写实例级 graph_spec / self.app / _in_program_run /
        # _program_run——并发会话的默认 loop 与程序 run 各用各的图，互不串扰。
        # 程序锁仍保留：to_graph_spec + build_graph 非廉价，且同 pid 并发重编译
        # 会互相覆盖 _programs[pid]（注册表竞态），串行化更稳。
        await self._program_lock.acquire()
        lock_held = True
        program_ctx: Optional[Dict[str, Any]] = None
        last_res: Dict[str, Any] = {"error": f"程序 {pid} 运行未产出结果"}
        try:
            for attempt in range(max_recompiles + 1):
                # —— 腐烂检测（环境漂移）前置门 ——
                rot = await asyncio.to_thread(self._check_program_rot, art)
                if rot and art.provenance.compiled_by == "manual":
                    # 手写工件不被 LLM 自动重写（毒回路纪律）：腐烂如实报错，人工修订
                    return {"error": f"程序 {pid} 腐烂（manual 归属，不自动重编译）：{rot}"}
                if rot:
                    if art.provenance.source_task:
                        logger.warning("[program-rot:%s] 程序 %s 腐烂：%s；尝试重编译自愈", thread_id[-8:], pid, rot)
                        try:
                            art = await self._recompile_program(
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
                local_app = build_graph(self, spec=bound.to_graph_spec(),
                                        assign_global=False)
                _ms = round((time.monotonic() - _t0) * 1000, 3)
                try:
                    self.ledger.record_compile(art.id, _ms, len(art.nodes))
                except Exception as _exc:  # noqa: BLE001 - 观测层故障绝不影响主流程
                    logger.debug("[ledger] record_compile skip: %s", _exc)
                logger.info("[program-route:%s] 命中程序 %s，物化 %d 节点运行（编译 %sms）", thread_id[-8:], art.id, len(art.nodes), _ms)
                # Nested calls need this lock too; only materialization/recompilation is serialized.
                self._program_lock.release()
                lock_held = False
                try:
                    last_res = await self._run_impl(thread_id, user_message,
                                                    model=model, app=local_app,
                                                    program=program_ctx)
                finally:
                    await self._program_lock.acquire()
                    lock_held = True

                # —— 运行失败 → 重编译自愈（至多 max_recompiles 次）——
                if last_res.get("pending"):
                    return last_res
                fail = self._program_run_failed(last_res, thread_id)
                if not fail:
                    return await self._verify_program_run(pid, thread_id, last_res, bound)
                if art.provenance.source_thread:
                    return await self._verify_program_run(pid, thread_id, last_res, bound)
                state = self.sessions.get(thread_id)
                if state is not None and state.tool_calls_log:
                    return await self._verify_program_run(pid, thread_id, last_res, bound)
                if art.provenance.compiled_by == "manual":
                    # 手写工件运行失败：如实返回，不让 LLM 重写人工成果（毒回路纪律）
                    return {"error": f"程序 {pid} 运行失败（manual 归属，不自动重编译）：{fail}"}
                if attempt >= max_recompiles or not art.provenance.source_task:
                    return last_res   # 如实返回失败，不兜底
                logger.warning("[program-recompile:%s] 运行失败：%s；尝试重编译", thread_id[-8:], fail[:200])
                try:
                    art = await self._recompile_program(
                        pid, art.provenance.source_task, feedback=fail, model=model)
                except Exception as exc:  # noqa: BLE001
                    return {"error": f"程序 {pid} 运行失败后重编译失败：{fail} → {type(exc).__name__}: {exc}"}
            return last_res
        finally:
            if lock_held:
                self._program_lock.release()

    def _check_program_rot(self, art) -> Optional[str]:
        """程序腐烂检测（环境漂移）。返回腐烂原因字符串或 None。

        当前仅检测最易发的两类腐爛（保持最小可用，不重型）：
        - tool 节点引用的工具已不存在于当前 registry（工具被卸载/改名）；
        - 拓扑合法性复检（防手工改库/版本错配导致的静默失效）。
        registry 不可用时不误报（返回 None，交给运行期真实失败信号）。
        """
        if art.provenance.environment:
            from app.program.lifecycle import environment_change
            from app.sandbox import _workdir
            changed = environment_change(art, self.registry, _workdir())
            if changed:
                return changed
        try:
            live = {t.name for t in self.registry.list_tools()}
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
        tool_names = [t.name for t in self.registry.list_tools()]
        out = await self.produce_program(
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
        self.register_program(new_art)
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
        async with self._lock_for(thread_id):
            return await self._run_impl(thread_id, user_message, model=model,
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
        return self.ledger.amortize(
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
        from app.program.producer import ProgramProducer

        async def _call(messages, m=None):
            # 流式调用：程序编译是大请求（长 prompt + 长输出），
            # 流式的超时是"无数据间隔"而非总时长，避免被总时长超时掐断。
            _model = m or self._active_model()
            if hasattr(self.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await self.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            # 兜底：router 没有 stream_chat（测试 mock / 旧适配器），走普通 chat
            r = await self.router.chat(messages, model=_model)
            return getattr(r, "content", None) or (r if isinstance(r, str) else "")

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        # ProduceError（重试耗尽 / 模型持续输出非法）直接上抛，由 API 层转成 502 带错误明细
        art = await producer.produce(task, tools=tools, model=model, feedback=feedback)
        out = art.model_dump()
        out["_produced"] = True
        out["_source_task"] = task
        if register:
            try:
                pid = self.register_program(art)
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
        art = art.bind_inputs()
        async with self._program_lock:
            program_ctx = {
                "program_id": art.id,
                "budget": art.budget.model_dump(),
                "artifact": art.model_dump(mode="json"),
            }
            from app.agent_engine import build_graph
            local_app = build_graph(self, spec=art.to_graph_spec(),
                                    assign_global=False)
        return await self._run_impl(thread_id, user_message, model=model,
                                    app=local_app, program=program_ctx)

    def _program_run_failed(self, res, thread_id: str) -> Optional[str]:
        """运行结果失败检测（与 _artifact_run_check 同源判定）。返回失败原因或 None。

        失败信号（任一即视为未跑通，需重编译）：
        - 节点失败（state.error 置位，最可靠，先于 res.error 检查）；
        - 返回结果带 error；- 命中 hitl 挂起（pending）；- 无 final_output（reply 空）。
        """
        st = self.sessions.get(thread_id)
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
        try:
            res = await self._run_artifact_once(art, thread_id, user_message, model)
        except Exception as exc:  # noqa: BLE001
            return f"程序执行抛异常：{type(exc).__name__}: {exc}"
        # state.error 信号比 res 的 error 字段更可靠——finalize 有时只回错误摘要、
        # 不带 error key，否则会误判「运行通过」而谎报 _run_verified（真机 run-autumn-ark-1 即此坑）。
        return self._program_run_failed(res, thread_id)

    async def produce_and_run(self, task: str, *, tools=None, model: Optional[str] = None,
                              run_thread_id: str, run_user_message: str,
                              register: bool = False,
                              register_verified: bool = False,
                              max_retries: int = 2) -> Dict[str, Any]:
        """静态编译可重试；真实执行仅一次，返回工件、验证状态及本次运行结果。"""
        from app.program.producer import ProgramProducer, ProduceError

        async def _call(messages, m=None):
            # 流式调用：程序编译是大请求（长 prompt + 长输出），
            # 流式的超时是"无数据间隔"而非总时长，避免被总时长超时掐断。
            _model = m or self._active_model()
            if hasattr(self.router, "stream_chat"):
                chunks: list = []
                def on_token(tok: str) -> None:
                    chunks.append(tok)
                r = await self.router.stream_chat(
                    messages, model=_model, on_token=on_token)
                return r.content or "".join(chunks)
            # 兜底：router 没有 stream_chat（测试 mock / 旧适配器），走普通 chat
            r = await self.router.chat(messages, model=_model)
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
        run_result = await self._run_artifact_once(art, run_thread_id, run_user_message, model)
        failure = self._program_run_failed(run_result, run_thread_id)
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
                pid = self.register_program(art, verified_ok=register_verified and failure is None)
                out["_registered_as"] = pid
            except Exception as exc:  # noqa: BLE001
                out["_register_error"] = f"{type(exc).__name__}: {exc}"
        return out

    # —— 对话主链自动生产（产线接通）——
    # 判定词表（宁缺毋滥：自动生产会烧编译成本，只有「疑似多步工具型新任务」才值得）。
    # 排除表：追问/闲聊/延续指令——这些永远不该触发编译。
    _AC_STOP = (
        "继续", "接着", "然后呢", "再说一遍", "详细说", "展开说", "细说", "什么意思",
        "啥意思", "能不能", "可以吗", "是吗", "是吗？", "为什么", "为啥", "凭什么",
        "谢谢你", "谢谢", "再见", "你好", "在吗", "你是谁", "你能做什么", "会做什么",
        "明白了", "了解", "哈哈", "嗯嗯", "好的吧", "换一个", "换种", "重新来",
        "再试一次", "再跑一遍", "再编译", "换个", "上次那个", "刚才那个", "之前说",
    )
    # 任务动词/产出意图（命中计数，≥2 才算候选；含具体工具名则 1 个即候选）
    _AC_TASK_MARKS = (
        "帮我", "请把", "请帮我", "整理", "汇总", "生成", "分析", "统计", "对比",
        "检查", "体检", "汇报", "报告", "做成", "制作", "列出", "找出", "计算",
        "翻译", "总结", "写份", "写一份", "生成一份", "跑一遍", "执行", "抽取",
        "提取", "归档", "分类", "合并", "拆分", "转换成", "可视化", "编译成程序",
    )
    # 具体工具/系统真名（snake_case 等，日常对话几乎不出现 → 单词即强信号）
    _AC_TOOL_NAMES = (
        "memory_tidy", "tavily", "context7", "imagegen", "filesystem", "read_file",
        "write_file", "subagent", "delegate", "sqlite",
    )
    # 日常泛词（高频、咨询/闲聊也常说）：单词出现**不足以**触发，须与任务动词
    # 同现（marks>=1）才算执行意图——实测「搜索和 tavily 有什么区别」「读文件的
    # 时候注意编码问题」这类咨询/闲聊句全靠此层拦截（0 概念漂移、可解释）。
    _AC_TOOL_GENERIC = (
        "查库", "搜一下", "搜索", "读文件", "写文件", "生成图片", "画一张",
        "读出来", "读取", "查一下", "跑一下",
    )
    # 咨询/确认句式（只否决工具信号路径，不否决 marks>=2 的强双动词路径——
    # 「对比 X 和 Y 的区别并整理」是真任务，不能被"区别"一票否决）。
    _AC_CONSULT = (
        "区别", "吗", "是不是", "对不对", "好不好", "有没有", "怎么样",
        "确认下", "确认一下", "什么意思",
    )

    def _looks_programmable(self, message: str) -> bool:
        """判定闸：这条消息是否疑似「可程序化的多步工具型新任务」。

        命中 → 值得现场编译一次程序现产现用；未命中 → 继续走既有 loop。
        设计纪律：宁缺毋滥（编译烧 token，闲聊/追问/短请求绝不触发）。
        """
        msg = (message or "").strip()
        if len(msg) < 12:
            return False
        if msg.startswith(("@program ", "/")):
            return False
        if any(s in msg for s in self._AC_STOP):
            return False
        marks = sum(1 for s in self._AC_TASK_MARKS if s in msg)
        if marks >= 2:
            return True
        # 工具信号路径（单词/泛词）：咨询与确认句式先否决——「搜索和 tavily 有
        # 什么区别」「tavily 支持中文搜索吗」话题高度相关但意图是咨询，embedding
        # 实测切不开（D:\Agent\_embed_gate_probe.py：区间重叠 -0.162），句式是
        # 唯一可靠的反向信号；只否决此路径，不波及 marks>=2 的强执行信号。
        if any(s in msg for s in self._AC_CONSULT):
            return False
        if any(t in msg.lower() for t in self._AC_TOOL_NAMES):
            return True
        generic = any(t in msg for t in self._AC_TOOL_GENERIC)
        return bool(generic and marks >= 1)

    async def _maybe_auto_compile(self, message: str, thread_id: str,
                                  model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """编译后在当前会话执行一次，直接返回真实结果，不重放外部副作用。"""
        if not self.enable_auto_compile:
            return None
        if self._ac_attempts.get(thread_id, 0) >= self._ac_max_per_thread:
            return None
        if not self._looks_programmable(message):
            return None
        self._ac_attempts[thread_id] = self._ac_attempts.get(thread_id, 0) + 1
        try:
            # 传完整 OpenAPI schema（含参数与必填标注），而非工具名列表：只给名字的话
            # 编译器无从知道必填参数，产出的程序会因 args 缺参在运行期 invalid_params
            # （实测 mcp-ecosystem-2026 的 tavily_extract 缺 urls）。用 _build_tools
            # 的输出（= 模型实际可见的工具集，含 SLOW 过滤），保证"编译即所见"。
            tools = self._build_tools(thread_id) if self.registry else None
            res = await self.produce_and_run(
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

    async def add_mcp_adapter(self, adapter: "MCPToolAdapter") -> List[str]:
        """运行时动态接入一个 MCP server（子 Agent 等）：握手 + 注册其全部工具。

        返回注册的工具名列表；接入后 ``_catalog_prompt`` 自动展示新工具组。
        """
        await adapter.initialize()
        names = adapter.register_to_synapse(self.registry)
        self._apply_adapter_sensitive(adapter)  # mcp.json 声明的敏感工具并入审批名单
        self._adapters.append(adapter)
        # 维护重连映射与故障状态（2026-09-11）：热挂载的自定义连接器同样是共享
        # 物理资源，运行时崩溃后必须能被 _try_reconnect_dead_adapters 自动恢复；
        # 新接入视为健康，清掉同名旧 server 残留的失败计数/节流/启动失败登记。
        self._adapter_by_source[adapter.name] = adapter
        self._adapter_start_failed.pop(adapter.name, None)
        self._adapter_last_failure.pop(adapter.name, None)
        self._global_group_failures.pop(adapter.name, None)
        for tid in list(self._group_failures.keys()):
            self._group_failures[tid].pop(adapter.name, None)
        return names

    async def remove_mcp_adapter(self, name: str) -> None:
        """运行时移除并关闭一个已接入的 MCP server，注销其全部工具。"""
        removed = [s.name for s in self.registry.list_tools() if s.source == name]
        for tname in removed:
            self.registry.unregister(tname)
        removed_adapter = None
        for i, a in enumerate(self._adapters):
            if a.name == name:
                removed_adapter = a
                await a.close()
                self._adapters.pop(i)
                break
        # 仅在 _adapter_start_failed（启动失败从未进 _adapters）的候选也要关闭
        if removed_adapter is None:
            removed_adapter = self._adapter_start_failed.get(name)
            if removed_adapter is not None:
                await removed_adapter.close()
        # 撤销其贡献的敏感工具标记（2026-09-11 Bug4）：仍被其他在线 adapter 声明
        # 的名字保留；硬编码 DEFAULT_SENSITIVE 永不因卸载连接器而被撤销。
        if removed_adapter is not None:
            applied = set(getattr(removed_adapter, "sensitive_applied", ()) or ())
            still_marked: set = set()
            for oa in self._adapters:
                still_marked |= set(getattr(oa, "sensitive_applied", ()) or ())
            from app.agent_engine import DEFAULT_SENSITIVE
            self.sensitive -= (applied - DEFAULT_SENSITIVE - still_marked)
        # 同步摘除重连/故障账本（2026-09-11 Bug5）：否则被移除的 source 仍留在
        # _dead_groups（计数残留）与 _adapter_by_source（adapter 已 close）里，
        # 下一轮 run 会被重连逻辑"复活"一个用户明确卸载的 server。
        self._adapter_by_source.pop(name, None)
        self._adapter_start_failed.pop(name, None)
        self._adapter_last_failure.pop(name, None)
        self._global_group_failures.pop(name, None)
        for tid in list(self._group_failures.keys()):
            self._group_failures[tid].pop(name, None)
        if self.active_groups and name in self.active_groups:
            self.active_groups.discard(name)
