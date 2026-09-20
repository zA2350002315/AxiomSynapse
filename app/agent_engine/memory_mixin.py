"""memory_mixin.py — 记忆蒸馏、会话提炼、长任务存档相关方法。

从 agent_engine.py 拆分，包含 4 个方法 + 4 个类常量：
- 长任务自动存档（_autosave_long_task）
- 会话提炼（_maybe_distill_conversation）
- 记忆主题归档（_distill_memories）
- 记忆摘要文档生成（_regen_brief_doc）
- 类常量（_CONV_DISTILL_TRIGGER / _CONV_DISTILL_PROMPT / _DISTILL_PROMPT / _BRIEF_PROMPT）

注意：_finalize 方法因复杂度较高（约 130 行，引用大量模块级常量），保留在 __init__.py 中。
"""
from __future__ import annotations
from app.config import get_config
from app.state_schema import sp

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Dict, Optional

from synapse_agent import SynapseState
from app.models_config import configured_default_model

logger = logging.getLogger("synapse_agent.agent_engine.memory")


class MemoryMixin:
    """记忆蒸馏相关方法的 mixin 类。

    与 ToolAgent 主类组合使用，通过 self 访问主类的所有属性和方法。
    """

    def _autosave_long_task(self, thread_id: str, state: SynapseState) -> None:
        """④ 长任务闭环的存档端：任务没跑完就自动落长程任务，供下一轮续跑。

        触发：本轮有计划，且（超步数截断 `_truncated` 或 计划仍有未完成步骤
        `plan_incomplete`）。已完成步数按 plan 的 done 标记统计，续跑时从剩余
        步骤接着跑，进度不再丢失。
        """
        plan = state.plan
        if not (isinstance(plan, list) and plan):
            return
        if not (sp.get(state, "_truncated") or state.plan_incomplete):
            return
        try:
            from app import tasks as _tasks

            # 步数截断时最后一步多半没产出（模型正要收尾就被掐断）；进度式打勾又可能
            # 已把它提前勾掉 → 这里把最后一步还原为未完成，保证续跑链不断。
            if sp.get(state, "_truncated"):
                for _s in reversed(plan):
                    if isinstance(_s, dict) and _s.get("done"):
                        _s["done"] = False
                        break
            goal = str(state.plan_origin or "")
            if not goal:
                for m in state.messages:
                    if m.get("role") == "user" and m.get("content"):
                        goal = str(m["content"])[:200]
                        break
            summary = ""
            for m in reversed(state.messages):
                if m.get("role") == "assistant" and m.get("content"):
                    summary = str(m["content"])[:500]
                    break
            t = _tasks.save_from_plan(thread_id, goal, plan, summary)
            if t:
                print(f"[longtask:{thread_id[-8:]}] 未完结任务已存档 {t['id']} "
                      f"({t['done_steps']}/{len(t['plan'])} 步，status={t['status']})", flush=True)
        except Exception as exc:  # noqa: BLE001 - 存档失败不影响本轮回复
            print(f"[longtask] 存档异常: {type(exc).__name__}: {str(exc)[:200]}", flush=True)

    # 会话提炼（P0，2026-09-05）：当轮用户消息含持久断言信号才值得花一次 cheap LLM。
    # 闸是宽信号（宁多勿漏）——提炼 prompt 自带"宁缺毋滥 + quote 可溯源"纪律兜底，
    # 断言类直入 user 事实，推断类走 note_candidate（同内容 2 次才转正，防自证污染）。
    _CONV_DISTILL_TRIGGER = re.compile(
        r"(我在|我是|我用|我有|我们|我的|项目|仓库|代码库|技术栈|框架|平台|环境|"
        r"住在|喜欢|习惯|偏好|不喜欢|讨厌|需要|不需要|不用|别|不要|以后|正在|"
        r"最近|已经|打算|换到|切到|迁移|部署|开发|上线|记得|我的电脑|这台机器)", re.S)
    _CONV_DISTILL_PROMPT = (
        "你是记忆提炼器。从一段对话中抽取值得长期记住的用户信息，最多 2 条。\n"
        "规则：\n"
        "① 只提炼用户陈述的持久信息（身份/环境/项目/使用习惯/风格偏好/决策）；\n"
        "② 当轮一次性任务请求（帮我查/给我写/把 X 做成 Y）不是记忆，禁止提炼；\n"
        "③ 禁止把 AI 回复内容、工具执行结果或注入的系统上下文当作记忆；禁止推断未明说内容；\n"
        "④ content 不超过 60 字，须直接可追溯到用户原话；\n"
        "⑤ 宁缺毋滥：无把握返回空数组。\n"
        "输出 JSON 数组："
        '[{"kind":"fact|preference","content":"…","asserted":true,"quote":"用户原话片段"}]。\n'
        "asserted=true 仅当该信息是用户明确断言（quote 必须能在用户消息原文中找到）；"
        "基于对话的合理推断则 asserted=false。只输出 JSON。")

    _DISTILL_PROMPT = (
        "你是记忆整理器。把零散记忆按主题合并成更少的条目："
        "只压缩改写，严禁新增或推断信息；保持原意；每条内容不超过 40 字。"
        "输出 JSON 数组（最多 5 条）："
        '[{"ids": [原编号...], "topic": "主题词", "content": "合并后内容"}]。'
        "无法归类的条目放进 topic=\"未归档\" 并保留原内容。只输出 JSON。")

    @staticmethod
    def _distill_log(msg: str) -> None:
        """蒸馏调试日志——写文件，pythonw 无 stdout 也能看到。"""
        try:
            import os as _os
            _path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))), "data", "distill_debug.log")
            _ts = __import__("datetime").datetime.now().strftime("%H:%M:%S")
            with open(_path, "a", encoding="utf-8") as _f:
                _f.write("[" + _ts + "] " + msg + "\n")
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("写蒸馏调试日志失败: %s", e)

    async def _maybe_distill_conversation(self, thread_id: str, user_text: str,
                                          reply: str) -> None:
        """会话提炼（P0 记忆漏斗·治"记不住"）：收尾后台抽 0~2 条事实/偏好。

        触发闸：信号正则命中（宽，宁多勿漏）+ 同线程 300s 节流（防每轮都烧 token）；
        提炼 prompt 自带宁缺毋滥 + quote 可溯源约束，不中即空数组零落库。

        落库分流（信任阶梯不破）：
        - asserted=true 且 quote 可在用户原文找到 → add(source=user, evidence=quote)
          直入 active——这是用户亲口断言，与 capture_user_directive 同级可信；
        - quote 校验不过（模型声称断言但原话对不上）→ 降级 note_candidate 防幻觉；
        - asserted=false（模型推断）→ note_candidate，同内容 2 次出现自动转正。
        任何失败静默——后台任务，提炼失败绝不影响主流程。
        """
        if not get_config().memory.mem_conv_distill:
            self._distill_log(f"SKIP config_off thread={thread_id[-8:]}")
            return
        text = (user_text or "").strip()
        if len(text) < 8 or not self._CONV_DISTILL_TRIGGER.search(text):
            self._distill_log(f"SKIP no_trigger len={len(text)} thread={thread_id[-8:]} text={text[:50]!r}")
            return
        ts = getattr(self, "_distill_ts", None)
        if ts is None:
            ts = self._distill_ts = {}
        now = time.time()
        # 防内存泄漏：每次触发时清理超过 10 分钟的过期条目（已结束会话的时间戳）
        if len(ts) > 100:
            cutoff = now - 600.0
            for _k in [k for k, v in ts.items() if v < cutoff]:
                ts.pop(_k, None)
        if now - ts.get(thread_id, 0.0) < 300.0:  # 同线程 5 分钟内不重复提炼
            self._distill_log(f"SKIP throttle thread={thread_id[-8:]} elapsed={now - ts.get(thread_id,0):.0f}s")
            return
        ts[thread_id] = now
        self._distill_log(f"TRIGGER thread={thread_id[-8:]} text={text[:80]!r}")
        material = (f"用户消息：{text[:600]}\n"
                    f"AI 回复：{(reply or '').strip()[:400]}")
        try:
            r = await self.router.chat(
                [{"role": "system", "content": self._CONV_DISTILL_PROMPT},
                 {"role": "user", "content": material}],
                model=self._active_model() or configured_default_model())
            raw = (r.content or "").strip()
            self._distill_log(f"LLM_RAW thread={thread_id[-8:]} resp={raw[:300]!r}")
            m = re.search(r"\[.*\]", raw, re.S)
            items = json.loads(m.group(0)) if m else []
            self._distill_log(f"PARSE thread={thread_id[-8:]} items={len(items) if items else 0}")
        except Exception as exc:  # noqa: BLE001 - 提炼失败静默（后台零损害）
            self._distill_log(f"ERROR thread={thread_id[-8:]} {type(exc).__name__}: {exc}")
            logger.debug("conv distill skipped: %s", exc)
            return
        added = cand = 0
        for it in (items or [])[:2]:
            if not isinstance(it, dict):
                continue
            kind = str(it.get("kind") or "")
            if kind not in ("fact", "preference"):
                continue
            content = str(it.get("content") or "").strip()[:80]
            quote = str(it.get("quote") or "").strip()[:200]
            if not content:
                continue
            asserted = bool(it.get("asserted"))
            # quote 校验：声称 user 断言但原话在用户消息里找不到 → 降级推断（防幻觉造假）
            # 取 quote 前 40 字（比 24 字更严格），且要求 quote 长度 ≥ 8（太短无校验意义）
            if asserted and quote and len(quote) >= 8 and quote[:40] not in text:
                asserted = False
            try:
                if asserted:
                    self._memory.add(kind, content, importance=3, source="user",
                                     evidence=quote or text[:120])
                    added += 1
                else:
                    self._memory.note_candidate(kind, content, importance=3,
                                                evidence=quote or text[:120])
                    cand += 1
            except Exception as exc:  # noqa: BLE001 - 单条落库失败不影响其余
                logger.debug("conv distill store: %s", exc)
        if added or cand:
            self._distill_log(f"RESULT thread={thread_id[-8:]} added={added} cand={cand}")
            print(f"[conv-distill:{thread_id[-8:]}] 提炼 {added} 条直入 + {cand} 条候选",
                  flush=True)
        else:
            self._distill_log(f"RESULT thread={thread_id[-8:]} added=0 cand=0 (LLM returned nothing usable)")

    async def _distill_memories(self) -> None:
        """记忆主题归档（M5.5）：闲置 user 事实 → 主题条目（consolidate 同频）。

        只压缩不新增；preference 不参与；原条目 retract(superseded_by) 留痕；
        任何失败静默跳过——记忆原样保留，零损害。
        """
        if not get_config().memory.memory_distill:
            return
        try:
            cands = self._memory.idle_user_facts(min_idle_days=14.0,
                                                 kinds=("fact",), limit=40)
        except Exception:  # noqa: BLE001
            return
        if len(cands) < 6:  # 没有足够素材就不花 token
            return
        listing = "\n".join(f"{c['id']}: {c['content'][:80]}" for c in cands)
        try:
            r = await self.router.chat(
                [{"role": "system", "content": self._DISTILL_PROMPT},
                 {"role": "user", "content": listing}],
                model=self._active_model() or configured_default_model())
            raw = (r.content or "").strip()
            m = re.search(r"\[.*\]", raw, re.S)
            merged = json.loads(m.group(0)) if m else []
        except Exception as exc:  # noqa: BLE001 - 蒸馏失败静默跳过
            logger.debug("memory distill skipped: %s", exc)
            return
        valid_ids = {c["id"] for c in cands}
        n_new = n_old = 0
        try:
            for item in merged[:5]:
                if not isinstance(item, dict):
                    continue
                src_ids = [int(i) for i in (item.get("ids") or [])
                           if int(i) in valid_ids]
                content = str(item.get("content") or "").strip()
                topic = str(item.get("topic") or "未归档").strip()[:20]
                if not content or not src_ids:
                    continue
                new_id = self._memory.add(
                    "fact", f"[{topic}] {content}"[:200],
                    importance=3, source="user")
                for sid in src_ids:
                    self._memory.retract(sid, superseded_by=new_id)
                    n_old += 1
                n_new += 1
        except Exception as exc:  # noqa: BLE001 - 半途失败不回滚（retreat 留痕可查）
            logger.debug("memory distill partial: %s", exc)
        if n_new:
            print(f"[memory-distill] 主题归档：{n_old} 条闲置事实 → {n_new} 条主题条目",
                  flush=True)
        # 归档完成后链式刷新摘要文档（MEMORY.md 层），保持注入内容不过期
        try:
            await self._regen_brief_doc()
        except Exception as exc:  # noqa: BLE001 - 摘要刷新失败不影响归档成果
            logger.debug("brief regen skipped: %s", exc)

    _BRIEF_PROMPT = (
        "你是档案管理员。把用户的长期记忆整理成一份主题化档案摘要（Markdown）。"
        "要求：① 按「项目与环境 / 偏好 / 待办」等主题分小节；"
        "② 多条零散事实合并成理解句，只压缩不新增不推断；"
        "③ 只使用给定材料里的信息；④ 全文不超过 300 字。"
        "只输出 Markdown 正文。")

    async def _regen_brief_doc(self) -> str:
        """从 user 事实蒸馏生成记忆摘要文档（MEMORY.md 层），落库并返回。

        修复（2026-09-05）：蒸馏按钮在非聊天上下文触发时 `_active_model()` 为 None，
        会回落到 router 默认模型（= models.json 首个注册模型 `deepseek/deepseek-v4-flash`，
        该 key 余额不足 402），LLM 调用抛错被 `run_coroutine_threadsafe` 静默吞掉、
        摘要永远空白。现显式回落到 `configured_default_model()`（用户设定的可用默认模型）。
        LLM 失败则向上抛，由 api_memory 的 done_callback 记录，不本地兜底。
        """
        facts = [mm for mm in self._memory.all()
                 if mm.get("source") == "user" and mm.get("status") == "active"]
        if not facts:
            # 无 active user 事实时清掉旧摘要，避免过期内容残留
            try:
                self._memory.set_doc("")
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            return ""
        facts.sort(key=lambda mm: mm.get("score") or 0, reverse=True)
        listing = "\n".join(
            f"- [{mm.get('kind')}] {mm.get('content','')[:100]}"
            for mm in facts[:30])
        model = self._active_model() or configured_default_model()
        r = await self.router.chat(
            [{"role": "system", "content": self._BRIEF_PROMPT},
             {"role": "user", "content": listing}],
            model=model)
        doc = (r.content or "").strip().strip("`")
        if doc:
            self._memory.set_doc(doc)
            print(f"[memory-brief] 摘要已更新（{len(doc)} 字）", flush=True)
        return doc
