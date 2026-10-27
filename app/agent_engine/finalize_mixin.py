"""agent_engine/finalize_mixin.py — 收尾产物登记与工具规格导出。"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List

from synapse_agent import SynapseState
from synapse_agent.keys import ENGINE_WARNS_KEY, INTERRUPT_KEY
from app.state_schema import sp
from app import session_io, skills_lib, artifacts
from app.graph_runtime.recovery import execution_summary

logger = logging.getLogger("synapse_agent.agent_engine")


# 终回复代码块采集（产物 type=code）：提取 ```lang ... ``` 围栏，去噪 + 去重
_CODE_BLOCK_RE = re.compile(r"```(\w*)\n(.*?)```", re.S)




def _reg_code_artifacts(thread_id: str, text: str) -> None:
    """从最终回复提取代码围栏登记为产物。

    B（收紧）：仅收**带语言标签**且 **≥5 行**的围栏——无标签的示意图/伪代码
    （如 '第 1 轮: [Sys] → 算 KV' 这类讲解用 ASCII 图）不再当产物。
    A（落盘）：snippet 同步写入 artifacts/code/ 实体文件，可下载（不再 DB-only）。
    app 类型：```app 代码块登记为「应用」产物，meta 保存完整 HTML 供前端 iframe 渲染。
    """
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
            # HTML 应用：提取标题，完整 HTML 存 meta，供前端 AppRenderer 直接渲染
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
        from app.prompts import PROMPTS_VERSION
        return PROMPTS_VERSION
    except Exception:  # noqa: BLE001
        return "unknown"




class FinalizeMixin:
    def _finalize(self, thread_id: str, state: SynapseState) -> Dict[str, Any]:
        """收尾：落盘 + 记忆反馈 + 情景快照 + 产物登记 + 组装结果字典。

        ⚠ 2026-09-04 事故修复：本方法曾被突触删除脚本误截断，result 字典丢失导致
        run() 返回 None → server `result.get("pending")` 抛 NoneType.get，前端先看到
        流式答案再被错误覆盖。**本方法必须返回一个 dict**（结果契约）。
        """
        self.sessions[thread_id] = state  # 保留多轮上下文（含挂起态）
        self._autosave_long_task(thread_id, state)  # 未完结任务 → 长程任务存档（可续跑）
        session_io.persist_session(self, thread_id, state)  # 落盘 SQLite（长程任务跨重启恢复）
        # 任务5：会话检查点 —— 正常完成时标记 completed，注销活跃会话
        try:
            from app import session_checkpoint as _sc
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
        # 睡眠巩固（记忆动态平衡）：每 20 次任务触发一次整理。
        # 三个维护动作（巩固 / LLM 归档 / 蒸馏技能淘汰）各自独立 try：
        # 任一失败不得连累其余（2026-09-11：prune 接活时发现 consolidate 抛错
        # 会把后续两个后台维护整体跳过）。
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
                # M5.5 主题归档（后台，一次便宜 LLM 调用；失败静默零损害）
                _t = loop.create_task(self._distill_memories())
                self._bg_tasks.add(_t)
                _t.add_done_callback(self._bg_tasks.discard)

                # 蒸馏技能"出"端维护（2026-09-11 接活 prune_distilled）：
                # 超上限淘汰最久未用 / 闲置 30 天且从未命中的 source=distill
                # 技能。后台线程跑文件删除，失败零损害，不影响主交付。
                async def _prune_skills() -> None:
                    try:
                        from app import skills_lib
                        n = await asyncio.to_thread(skills_lib.prune_distilled)
                        if n:
                            logger.info(f"[skills] 蒸馏技能淘汰 {n} 个（上限/闲置策略）")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)

                _tp = loop.create_task(_prune_skills())
                self._bg_tasks.add(_tp)
                _tp.add_done_callback(self._bg_tasks.discard)
        # 记忆反馈（记忆即决策·闭环）：正常产出 +0.5 强化，无产出 -1 衰减，score<=0 自动淘汰
        # 审批挂起（intr）不衰减：任务只是暂停等用户确认，不是记忆的错
        mem_ids = state.used_memories or []
        if mem_ids and not intr and not sp.get(state, "_program_artifact"):
            has_reply = bool(state.final_output) or any(
                m.get("role") == "assistant" and m.get("content") for m in state.messages
            )
            delta = 0.5 if has_reply and not state.error and not sp.get(state, "_truncated") else -1.0
            for mid in mem_ids:
                self._memory.feedback(mid, delta)
        # 超级进化记忆 · 第 1 层：原文自动存档（FTS5 全文检索，零 LLM 成本）
        try:
            n = self._transcripts.log_messages(thread_id, state.messages)
            if n:
                logger.info(f"[transcript:{thread_id[-8:]}] 新增 {n} 条原文存档")
        except Exception as exc:  # noqa: BLE001 - 存档失败不影响主流程
            logger.error("[transcript] 存档异常: %s: %s", type(exc).__name__, str(exc)[:200])
        if intr:
            return {
                "pending": True,
                "thread_id": thread_id,
                "task": intr.get("task"),
                "tool_call": intr.get("payload", {}).get("tool_call"),
            }
        # 情景层：会话快照（描述性 digest，零 LLM 成本）——存"发生了什么"，
        # 不存"该怎么做"（教训式自学习已于 09-03 整体砍除）。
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
        # 会话提炼（P0 记忆漏斗）：后台 cheap LLM 抽 0~2 条事实/偏好——用户断言直入
        # user 事实、推断走候选，节流+信号闸控成本，失败零损害（绝不阻塞返回）。
        # 去重：本轮 AI 已主动调用 remember 工具写入记忆 → 跳过后台蒸馏，避免重复/conflict。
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
        # 产物登记：终回复中的代码块（type=code）
        try:
            _reg_code_artifacts(thread_id, state.final_output or "")
        except Exception as exc:  # noqa: BLE001 - 采集失败不影响主流程
            logger.warning("finalize 兜底吞异常: %s: %s", type(exc).__name__, exc, exc_info=True)
        # —— 节点失败兜底（机制层，2026-09-06）——
        # llm_node 等 non-retryable 失败（服务商内容审核 400 / 网络中断 / 限流）在
        # core._execute_node 被吞进 state.error 后，final_output 常为空（final_node 未
        # 跑到）或残存原始工具输出——绝不把「空答复/工具转储」静默当回答甩给用户
        # （diag-crypto-p3 实测：HTTP 400 sensitive → final_output=None → reply=None，
        # 前端表现为"问了没回答"）。组装如实失败答复：错误 + 进展 + 可执行建议。
        # 收窄条件：仅 final_output 缺失/工具转储时合成——HITL 用户拒绝（Human
        # rejected）等已有正常回复的错误语义保留原样，不被通用话术覆盖。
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
                # HITL 用户拒绝 ≠ 引擎错误：如实确认"已拒绝"，不套通用失败话术。
                # （此前该路径 reply=None → 前端空回复，同为"问了没答"）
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
        # 无错误但 final_output 为空：agent 调完工具后最终节点没产出文本，
        # 从 messages 取最后一条有内容的 assistant 消息兜底（避免前端空回复）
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
        # 最终兜底：任何路径都没产出文本时，给用户一个明确的空回复说明，
        # 而不是静默返回空字符串导致前端空气泡（"问了没答"）。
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
            # 机制徽标（前端回合 meta）：技能使用 / 引擎提醒
            "skills_used": list(dict.fromkeys(state.skills_used)),
            "engine_warns": sp.get(state, ENGINE_WARNS_KEY, []),
            "plan": [dict(p) for p in (state.plan or [])],  # T5 计划卡片数据源
            "prompts_version": _prompts_version(),  # 提示词版本进 trace（可回溯）
            # 真实 LLM A/B 指标（整轮累计，非单次）+ 缓存命中遥测
            "total_tokens": state.total_tokens,
            "input_tokens": state.input_tokens,
            "cache_read_tokens": state.cache_read_tokens,
            "cache_creation_tokens": state.cache_creation_tokens,
            "cache_hit_rate": (
                round(state.cache_read_tokens /
                      state.input_tokens, 4)
                if state.input_tokens else 0.0
            ),
            # A2A 委派转录：远程 Agent 协作对话（已结构化），前端内联展开块渲染
            "a2a_delegations": sp.get(state, "_a2a_delegations", []),
            # 工具 TTL 缓存命中数（本轮）：前端可见的成本优化徽标
            "tool_cache_hits": sp.get(state, "_tool_cache_hits", 0),
            "execution": execution_summary(state),
        }



    def tool_specs(self) -> List[Dict[str, Any]]:
        """已注册工具清单（供前端展示，含来源分组与激活状态）。

        2026-09-07：追加 SLOW_TOOL_HINT 和 TOOL_USAGE_HINT 警告，与 LLM 注入保持一致。
        """
        # 当前模式下各工具是否需要人工审批（反映 hitl_mode 而非仅敏感名单）
        if self.hitl_mode == "full":
            needs = lambda _n: False
        elif self.hitl_mode == "strict":
            needs = lambda _n: True
        else:
            needs = lambda n: n in self.sensitive
        # 按名称字母排序：稳定、可预测，不做固定优先级干预
        sorted_tools = sorted(
            self.registry.list_tools(),
            key=lambda s: s.name
        )
        result = []
        for s in sorted_tools:
            # 把警告放在描述前面，避免被截断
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

