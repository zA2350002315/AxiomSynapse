"""agent_engine/finalize_mixin.py — 收尾产物登记与工具规格导出。"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List

from synapse_agent import SynapseState
from synapse_agent.keys import ENGINE_WARNS_KEY, INTERRUPT_KEY
from app.services.state_schema import sp
from app.memory import session_io
from app.services import skills_lib
from app.services import artifacts
from app.graph_runtime.recovery import execution_summary

logger = logging.getLogger("synapse_agent.agent_engine")

_CODE_BLOCK_RE = re.compile(r"```(\w*)\n(.*?)```", re.S)

def _reg_code_artifacts(thread_id: str, text: str) -> None:
    """从最终回复提取代码围栏登记为产物。"""
    seen = set()
    seq = 0
    for m in _CODE_BLOCK_RE.finditer(text or ""):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2).strip()
        if not lang or lang in ("text", "plain", "txt"):
            continue  # 无语言标签 = 示意图/伪代码，不收
        if code.count("\n") + 1 < 5:
            continue  # 少于 5 行不收
        key = (lang, code[:120])
        if key in seen:
            continue
        seen.add(key)
        seq += 1
        first = code.splitlines()[0].strip()[:48] if code.splitlines() else lang
        if lang == "app":
            title_m = re.search(r"<title[^>]*>([^<]+)</title>", code, re.I)
            app_title = title_m.group(1).strip() if title_m else (first or "可交互应用")
            artifacts.add(
                thread_id=thread_id, type="app",
                name=app_title, uri="", source="reply",
                meta={"html": code, "title": app_title},
            )
        else:
            rel = artifacts.stage_code_text(code, thread_id, lang, first, seq)
            artifacts.add(
                thread_id=thread_id, type="code",
                name=first or lang, uri=rel or "", source="reply",
                meta={"lang": lang, "snippet": code[:3000]},
            )

def _prompts_version() -> str:
    """当前提示词包版本（惰性导入防循环依赖）。"""
    try:
        from app.models.prompts import PROMPTS_VERSION
        return PROMPTS_VERSION
    except Exception:  # noqa: BLE001
        return "unknown"

class FinalizeMixin:
    def _finalize(self, thread_id: str, state: SynapseState) -> Dict[str, Any]:
        """收尾：落盘 + 记忆反馈 + 情景快照 + 产物登记 + 组装结果字典。"""
        self.sessions[thread_id] = state  # 保留多轮上下文（含挂起态）
        self._autosave_long_task(thread_id, state)  # 未完结任务 → 长程任务存档（可续跑）
        session_io.persist_session(self, thread_id, state)  # 落盘 SQLite（长程任务跨重启恢复）
        try:
            from app.memory import session_checkpoint as _sc
            contract = (sp.get(state, "_program_artifact") or {}).get("acceptance") or {}
            awaiting_acceptance = bool(contract.get("tests") or contract.get("artifacts"))
            if not sp.get(state, INTERRUPT_KEY) and not state.error and not sp.get(state, "_truncated") and not awaiting_acceptance:
                _sc.mark_completed(thread_id, state)
            elif not sp.get(state, INTERRUPT_KEY) and (state.error or sp.get(state, "_truncated")):
                _sc.mark_interrupted(thread_id, state)
            _sc.unregister_active_session(thread_id)
        except Exception:  # noqa: BLE001
            pass
        intr = sp.get(state, INTERRUPT_KEY)
        self._task_count = getattr(self, "_task_count", 0) + 1
        if self._task_count % 20 == 0:
            try:
                self._memory.consolidate()
            except Exception as exc:  # noqa: BLE001
                logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                _t = loop.create_task(self._distill_memories())
                self._bg_tasks.add(_t)
                _t.add_done_callback(self._bg_tasks.discard)

                async def _prune_skills() -> None:
                    try:
                        from app.services import skills_lib
                        n = await asyncio.to_thread(skills_lib.prune_distilled)
                        if n:
                            logger.info(f"[skills] 蒸馏技能淘汰 {n} 个（上限/闲置策略）")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)

                _tp = loop.create_task(_prune_skills())
                self._bg_tasks.add(_tp)
                _tp.add_done_callback(self._bg_tasks.discard)
        mem_ids = state.used_memories or []
        if mem_ids and not intr and not sp.get(state, "_program_artifact"):
            has_reply = bool(state.final_output) or any(
                m.get("role") == "assistant" and m.get("content") for m in state.messages
            )
            delta = 0.5 if has_reply and not state.error and not sp.get(state, "_truncated") else -1.0
            for mid in mem_ids:
                self._memory.feedback(mid, delta)
        try:
            n = self._transcripts.log_messages(thread_id, state.messages)
            if n:
                logger.info(f"[transcript:{thread_id[-8:]}] 新增 {n} 条原文存档")
        except Exception as exc:  # noqa: BLE001 - 存档失败不影响主流程
            logger.error("[transcript] 存档异常: %s: %s", type(exc).__name__, str(exc)[:200])
        if intr:
            return self._pending_approval_result(state)
        try:
            _last_req = next((m.get("content", "") for m in reversed(state.messages)
                              if m.get("role") == "user"), "")
            _tools_seq = " → ".join((state.tools_used or [])[:6]) or "无工具"
            _outcome = "完成" if state.final_output and not state.error and not sp.get(state, "_truncated") else (
                "中断" if state.error or sp.get(state, "_truncated") else "无产出")
            if sp.get(state, "_program_artifact") and _outcome == "完成":
                _outcome = "待验收"
            self._memory.add_scene(thread_id, f"请求：{_last_req[:120]}｜工具：{_tools_seq}｜结果：{_outcome}")
        except Exception as exc:  # noqa: BLE001 - 情景落盘失败不影响交付
            logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)
        _used_remember = "remember" in (state.tools_used or [])
        if not _used_remember:
            try:
                _loop = asyncio.get_running_loop()
                _t = _loop.create_task(self._maybe_distill_conversation(
                    thread_id, _last_req or "", state.final_output or ""))
                self._bg_tasks.add(_t)
                _t.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass
        else:
            self._distill_log(f"SKIP remember_already_used thread={thread_id[-8:]}")
        try:
            _reg_code_artifacts(thread_id, state.final_output or "")
        except Exception as exc:  # noqa: BLE001 - 采集失败不影响主流程
            logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)
        _fo = state.final_output or ""
        if state.error and (not _fo.strip() or _fo.lstrip().startswith(("<untrusted_data>", "{", "["))):
            _err_short = str(state.error).split("]: ", 1)[-1] if "]:" in str(state.error) else str(state.error)
            _took = " → ".join((state.tools_used or [])[:6]) or "无"
            _prev = ""
            for _m in reversed(state.messages):
                if _m.get("role") == "assistant" and _m.get("content") and not _m.get("tool_calls"):
                    _prev = _m["content"]
                    break
            if "Human rejected" in str(state.error) or "rejected" in str(state.error).lower():
                state.final_output = (f"已按你的要求拒绝执行该操作"
                                      f"{('（' + _err_short.split('rejected', 1)[-1].strip(' :()')[:120] + '）') if 'rejected' in _err_short else ''}。"
                                      "如需重新执行请再次说明。")
            else:
                _lines = ["⚠️ 引擎中途出错，未能生成最终答复。",
                          f"- 错误：{_err_short[:260]}",
                          f"- 已执行 {state.step_count} 步，工具：{_took}"]
                if _prev:
                    _lines.append(f"- 出错前进展：{_prev[:180]}")
                _lines.append("- 建议：重发一次；若持续失败可在「模型配置」切换模型，或把问题拆小后重试。")
                state.final_output = "\n".join(_lines)
        if not state.error and not (state.final_output or "").strip():
            for _m in reversed(state.messages):
                if _m.get("role") == "user":
                    break  # 不跨轮
                if _m.get("role") != "assistant":
                    continue
                _c = _m.get("content")
                if isinstance(_c, list):
                    _c = "".join(p.get("text", "") for p in _c if isinstance(p, dict) and p.get("type") == "text")
                if _c and str(_c).strip() and not _m.get("tool_calls"):
                    state.final_output = str(_c)
                    break
        if not (state.final_output or "").strip():
            _tools = state.tools_used or []
            _steps = state.step_count or 0
            if _tools:
                state.final_output = (
                    f"（本轮执行了 {_steps} 步、调用了 {len(_tools)} 个工具"
                    f"：{'、'.join(_tools[:5])}{'…' if len(_tools) > 5 else ''}，"
                    "但模型未产出最终文本回复。可尝试追问「总结一下结果」或重发。）"
                )
            else:
                state.final_output = "（模型未返回内容，请重试或切换模型后再试。）"
        return {
            "reply": state.final_output,
            "tools_used": state.tools_used,
            "tool_calls": state.tool_calls_log,  # 逐次调用明细：工具调用成功率统计源
            "images": list(dict.fromkeys(state.generated_images)),  # 去重，前端画廊
            "thinking_logs": state.thinking_logs,
            "step_count": state.step_count,
            "memories_used": len(mem_ids),  # 本轮注入的记忆条数（记忆即决策·前端可见）
            "skills_used": list(dict.fromkeys(state.skills_used)),
            "engine_warns": sp.get(state, ENGINE_WARNS_KEY, []),
            "plan": [dict(p) for p in (state.plan or [])],  # T5 计划卡片数据源
            "prompts_version": _prompts_version(),  # 提示词版本进 trace（可回溯）
            "total_tokens": state.total_tokens,
            "input_tokens": state.input_tokens,
            "cache_read_tokens": state.cache_read_tokens,
            "cache_creation_tokens": state.cache_creation_tokens,
            "cache_hit_rate": (
                round(state.cache_read_tokens /
                      state.input_tokens, 4)
                if state.input_tokens else 0.0
            ),
            "a2a_delegations": sp.get(state, "_a2a_delegations", []),
            "tool_cache_hits": sp.get(state, "_tool_cache_hits", 0),
            "execution": execution_summary(state),
        }

    def tool_specs(self) -> List[Dict[str, Any]]:
        """已注册工具清单（供前端展示，含来源分组与激活状态）。"""
        if self.hitl_mode == "full":
            needs = lambda _n: False
        elif self.hitl_mode == "strict":
            needs = lambda _n: True
        else:
            needs = lambda n: n in self.sensitive
        sorted_tools = sorted(
            self.registry.list_tools(),
            key=lambda s: s.name
        )
        result = []
        for s in sorted_tools:
            prefix = ""
            if s.name in self.SLOW_TOOL_HINT:
                prefix += self.SLOW_TOOL_HINT[s.name] + " "
            if s.name in self.TOOL_USAGE_HINT:
                prefix += self.TOOL_USAGE_HINT[s.name] + " "
            desc = prefix + s.description
            result.append({
                "name": s.name,
                "description": desc[:150],  # 增加截断长度，确保警告可见
                "sensitive": s.name in self.sensitive,
                "needs_approval": needs(s.name),
                "source": s.source or "local",
                "priority": s.priority,
                "active": (
                    self.active_groups is None
                    or s.source is None
                    or s.source in self.active_groups
                ),
            })
        return result

