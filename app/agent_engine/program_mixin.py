"""program_mixin.py — 程序管理薄委派门面（实现位于 services/program_registry.py 与 services/program_executor.py）。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from app.agent_engine.services.program_executor import ProgramExecutionService
from app.agent_engine.services.program_registry import ProgramRegistryService

logger = logging.getLogger("synapse_agent.agent_engine.program")

def _reg(owner: Any) -> ProgramRegistryService:
    svc = owner.__dict__.get("_program_registry_service")
    if svc is None:
        svc = ProgramRegistryService(owner)
        owner.__dict__["_program_registry_service"] = svc
    return svc

def _exe(owner: Any) -> ProgramExecutionService:
    svc = owner.__dict__.get("_program_execution_service")
    if svc is None:
        svc = ProgramExecutionService(owner)
        owner.__dict__["_program_execution_service"] = svc
    return svc

class ProgramMixin:
    _AC_STOP = ProgramExecutionService._AC_STOP
    _AC_TASK_MARKS = ProgramExecutionService._AC_TASK_MARKS
    _AC_TOOL_NAMES = ProgramExecutionService._AC_TOOL_NAMES
    _AC_TOOL_GENERIC = ProgramExecutionService._AC_TOOL_GENERIC
    _AC_CONSULT = ProgramExecutionService._AC_CONSULT

    @property
    def program_registry_service(self) -> ProgramRegistryService:
        return _reg(self)

    @property
    def program_execution_service(self) -> ProgramExecutionService:
        return _exe(self)

    def set_program_routing(self, on: bool) -> bool:
        return _reg(self).set_program_routing(on)

    def register_program(self, source, *, verified_ok: bool=False, persist: bool=True, acceptance_passed: Optional[bool]=None) -> str:
        return _reg(self).register_program(source, verified_ok=verified_ok, persist=persist, acceptance_passed=acceptance_passed)

    def scan_programs_dir(self, directory: Optional[Union[str, Path]]=None) -> int:
        return _reg(self).scan_programs_dir(directory)

    def _programs_dir(self) -> Path:
        return _reg(self)._programs_dir()

    def _persist_artifact(self, art) -> Path:
        return _reg(self)._persist_artifact(art)

    def _artifact_on_disk(self, pid: str) -> Optional[Path]:
        return _reg(self)._artifact_on_disk(pid)

    def _apply_registry_deprecations(self) -> None:
        return _reg(self)._apply_registry_deprecations()

    def unregister_program(self, pid: str) -> Dict[str, Any]:
        return _reg(self).unregister_program(pid)

    def set_program_enabled(self, pid: str, enabled: bool) -> Dict[str, Any]:
        return _reg(self).set_program_enabled(pid, enabled)

    def update_program_match(self, pid: str, *, keywords: Optional[List[str]]=None, regex: Optional[str]=None) -> Dict[str, Any]:
        return _reg(self).update_program_match(pid, keywords=keywords, regex=regex)

    def promote_program(self, pid: str, *, capability: Optional[str]=None, keywords: Optional[List[str]]=None, parameterize: bool=False) -> Dict[str, Any]:
        return _reg(self).promote_program(pid, capability=capability, keywords=keywords, parameterize=parameterize)

    def list_programs(self) -> List[Dict[str, Any]]:
        return _reg(self).list_programs()

    def _program_accepted(self, art, *, run_recorded_tests: bool=True) -> bool:
        return _reg(self)._program_accepted(art, run_recorded_tests=run_recorded_tests)

    async def program_session(self, thread_id: str) -> Dict[str, Any]:
        return await _reg(self).program_session(thread_id)

    async def _auto_save_session_program(self, thread_id: str) -> Optional[Dict[str, Any]]:
        return await _reg(self)._auto_save_session_program(thread_id)

    async def _capture_auto_program_result(self, thread_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
        return await _reg(self)._capture_auto_program_result(thread_id, result)

    async def save_session_program(self, thread_id: str, paths: List[str], expected: Optional[Dict[str, str]]=None, query_digest: Optional[str]=None, app_sha256s: Optional[List[str]]=None, *, automatic: bool=False, lock_held: bool=False) -> Dict[str, Any]:
        return await _reg(self).save_session_program(thread_id, paths, expected, query_digest, app_sha256s, automatic=automatic, lock_held=lock_held)

    def _load_program_artifact(self, pid: str):
        return _reg(self)._load_program_artifact(pid)

    def _record_program_result(self, thread_id: str, result: dict, info: dict) -> dict:
        return _exe(self)._record_program_result(thread_id, result, info)

    def _invalidate_program(self, art, reason: str) -> None:
        return _exe(self)._invalidate_program(art, reason)

    async def _verify_program_run(self, pid: str, thread_id: str, result: dict, art=None) -> dict:
        return await _exe(self)._verify_program_run(pid, thread_id, result, art)

    def _route_program(self, message: str) -> Optional[str]:
        return _exe(self)._route_program(message)

    async def _llm_judge_program_reuse(self, message: str, *, model: Optional[str]=None) -> Optional[Dict[str, Any]]:
        return await _exe(self)._llm_judge_program_reuse(message, model=model)

    async def run_program(self, pid: str, thread_id: str, user_message: str, model: Optional[str]=None, arguments: Optional[Dict[str, Any]]=None) -> Dict[str, Any]:
        return await _exe(self).run_program(pid, thread_id, user_message, model, arguments)

    async def _exec_program(self, pid: str, thread_id: str, user_message: str, model: Optional[str]=None, max_recompiles: int=1, arguments: Optional[Dict[str, Any]]=None, explicit: bool=False) -> Dict[str, Any]:
        return await _exe(self)._exec_program(pid, thread_id, user_message, model, max_recompiles, arguments, explicit)

    async def _exec_program_inner(self, pid: str, thread_id: str, user_message: str, model: Optional[str]=None, max_recompiles: int=1, arguments: Optional[Dict[str, Any]]=None, explicit: bool=False) -> Dict[str, Any]:
        return await _exe(self)._exec_program_inner(pid, thread_id, user_message, model, max_recompiles, arguments, explicit)

    def _check_program_rot(self, art) -> Optional[str]:
        return _exe(self)._check_program_rot(art)

    async def _recompile_program(self, pid: str, task: str, *, feedback: Optional[str]=None, model: Optional[str]=None):
        return await _exe(self)._recompile_program(pid, task, feedback=feedback, model=model)

    async def run_baseline(self, pid: str, thread_id: str, user_message: str, model: Optional[str]=None) -> Dict[str, Any]:
        return await _exe(self).run_baseline(pid, thread_id, user_message, model)

    def amortize_program(self, pid: str, runs: int=10, compile_cost: int=0, loop_per_run: Optional[int]=None) -> Dict[str, Any]:
        return _exe(self).amortize_program(pid, runs, compile_cost, loop_per_run)

    async def produce_program(self, task: str, *, tools=None, model: Optional[str]=None, register: bool=False, max_retries: int=2, feedback: Optional[str]=None) -> Dict[str, Any]:
        return await _exe(self).produce_program(task, tools=tools, model=model, register=register, max_retries=max_retries, feedback=feedback)

    async def _run_artifact_once(self, art, thread_id: str, user_message: str, model: Optional[str]=None) -> Dict[str, Any]:
        return await _exe(self)._run_artifact_once(art, thread_id, user_message, model)

    def _program_run_failed(self, res, thread_id: str) -> Optional[str]:
        return _exe(self)._program_run_failed(res, thread_id)

    async def _artifact_run_check(self, art, thread_id: str, user_message: str, model: Optional[str]=None) -> Optional[str]:
        return await _exe(self)._artifact_run_check(art, thread_id, user_message, model)

    async def produce_and_run(self, task: str, *, tools=None, model: Optional[str]=None, run_thread_id: str, run_user_message: str, register: bool=False, register_verified: bool=False, max_retries: int=2) -> Dict[str, Any]:
        return await _exe(self).produce_and_run(task, tools=tools, model=model, run_thread_id=run_thread_id, run_user_message=run_user_message, register=register, register_verified=register_verified, max_retries=max_retries)

    def _looks_programmable(self, message: str) -> bool:
        return _exe(self)._looks_programmable(message)

    async def _maybe_auto_compile(self, message: str, thread_id: str, model: Optional[str]=None) -> Optional[Dict[str, Any]]:
        return await _exe(self)._maybe_auto_compile(message, thread_id, model)
