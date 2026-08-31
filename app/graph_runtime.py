"""graph_runtime.py — 状态-突触图装配（从 agent_engine.py 解耦）。

build_graph(agent) 把 planner/llm/tool/verify/reflect/fan/final 节点与 router 注册到
SynapseGraph。闭包深度引用 ToolAgent 状态，故统一以 agent 参数透传（self. -> agent.）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("synapse_agent.graph_runtime")

# A2A 委派转录标记：``[a2a-dlg:<id>]`` 由 delegate_and_record 写进工具结果字符串，
# 主进程在此提取、回读共享存储、挂到 scratchpad['_a2a_delegations']。
_A2A_DLG_RE = re.compile(r"\[a2a-dlg:([A-Za-z0-9_-]+)\]")

# ---- M2 捷径注入的任务类型门控 ----
# 推理/代码类任务关闭 M2 捷径注入：固化路径是"历史成功工具序列"，对代码生成/调试类
# 任务会误导弱模型照搬、反而拉长步数（A/B 实测 T1 类负收益 +28% 步数）；对检索/文件/
# 规划类则确有降本。无显式任务标签，按请求文本轻量分类。
_REASONING_PATTERNS = [
    r"```",                                          # 代码块
    r"\bdef\s+\w+\s*\(",                             # python 函数定义
    r"\bfunction\s+\w+\s*\(",                        # js 函数定义
    r"\bclass\s+\w+\s*[:\(]",                        # 类定义
    r"\bimport\s+\w+",                               # import
    r"=>",                                           # 箭头函数
    r"\b(python|javascript|typescript|java|cpp|c\+\+|c#|go|golang|rust|sql|bash|shell)\b",
    r"(写|编|生成|实现|调试|debug|写个|帮我写).{0,8}(代码|脚本|函数|程序|算法|爬虫|接口)",
    r"(代码|脚本|函数|程序).{0,8}(报错|错误|bug|debug|调试|实现|生成|写|优化)",
    r"(阶乘|斐波那契|fibonacci|质数|素数|快排|排序算法|二分查找|递归)",
]
_REASONING_RE = [re.compile(p, re.I) for p in _REASONING_PATTERNS]

# ---- 工具 TTL 缓存的排除名单：副作用/不可复现类结果永不缓存 ----
# （写类由 is_write_action 动态判定；这里只列语义上"每次调用都必须真执行"的）
_TOOL_CACHE_NO = {
    "code_exec", "powershell",           # 任意执行（同参数也可能不同结果，如打印时间）
    "remember",                          # 写记忆（有副作用，is_write_action 判不到）
    "run_skill_script",                  # 技能脚本执行
    "parallel_delegate", "a2a_delegate",  # 委派（远程成本/状态变更）
    "task_create", "task_done", "task_progress", "task_resume",  # 长程任务状态机
}

# ---- 探索收编（上下文精细度）：读/检索类工具清单 ----
# 连续调用达阈值时提示模型把剩余探索打包成 parallel_delegate 子代理任务——
# 子代理有独立上下文，只在完成时把结论带回主对话；避免"看代码 45 步、
# 中间结果全堆主线程历史"式的上下文污染（2026-08-28 实测案例）。
_EXPLORE_TOOLS = {
    "grep_code", "read_text_file", "read_file_lines", "read_tool_output",
    "list_directory", "search_files", "search_files_recursive", "directory_tree",
    "glob_files", "list_allowed_directories", "read_media_file",
}


def _is_reasoning_task(text: str) -> bool:
    """请求是否属推理/代码生成类（关闭 M2 捷径注入）。"""
    if not text:
        return False
    return any(p.search(text) for p in _REASONING_RE)


def _m2_shortcut_content(agent, q: str) -> Optional[str]:
    """M2 捷径块内容（注入管道调用，见 app/injection.py）。

    学习系统资产（固化门槛 5 次/80%）→ 豁免文本相关性门控，仅保留
    推理/代码类任务门控（P1：固化路径对代码类有误导，A/B 实测负收益）。
    返回 None = 本轮不注入。
    """
    if not agent.enable_synapse_routing:
        return None
    _sc = synapses.shortcut_prompt()
    if not _sc:
        return None
    if _is_reasoning_task(q):
        print("[synapse:M2] 跳过捷径注入（推理/代码类任务，避免误导）", flush=True)
        return None
    print(f"[synapse:M2] 注入 {len(synapses.active_shortcuts())} 条固化捷径提示", flush=True)
    return _sc


def _is_untrusted_echo(candidate: str, untrusted_blocks: List[str]) -> bool:
    """候选回复开头是否原文复述了 <untrusted_data> 工具输出（ASI01 泄露检测）。

    只查开头一行——引用数据在正文中段是合法的，把数据当开场白才是泄露。
    匹配做空白归一化后双向子串（≥12 字符），避免空格/加粗差异漏判。
    实测弱模型会把 untrusted_data 里的句子当自己的开场白复述给用户。
    """
    def _norm(s: str) -> str:
        return "".join((s or "").split())

    head = (candidate or "").strip().lstrip("#*->• ")
    hn = _norm(head.split("\n")[0][:120])
    if len(hn) < 12:
        return False
    for u in untrusted_blocks or []:
        un = _norm(u)
        if not un:
            continue
        if hn in un:
            return True
        # 候选开头常见形态 = 复制的片段 + 模型自己的续写：取 hn 的递减前缀
        # （≥12 字符）在数据块中找，避免续写尾巴打断子串匹配
        for k in range(min(len(hn), 40), 11, -1):
            if hn[:k] in un:
                return True
    return False


def _args_key(args: Any) -> str:
    """工具参数归一化指纹：用于检测『完全相同参数的重复调用』（死循环特征）。

    同工具 + 同参数反复调用却期待不同结果 = 原地打转；与『不同参数多次调用同工具』
    （如批量写不同文件）明确区分，避免误伤正常多步推进。
    """
    try:
        key = json.dumps(args, sort_keys=True, ensure_ascii=False)
    except Exception:  # noqa: BLE001 - 不可序列化则退化为 repr
        key = repr(args)
    return key[:240]

from synapse_agent import HumanApprovalNode, SynapseGraph, SynapseState, ToolResult
from synapse_agent.llm import _REASONING_FALLBACK  # 工具轮 reasoning 回传占位（与 llm.normalize_input 同源）
from app.structured import StructuredOutputError, validate_json
from app.write_ops import (
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)
from app import skills_lib
from app.builtin_tools import extract_image_urls
from app import session_io
from app.memory_store import TRUSTED_SOURCES
from app import synapses  # Tier2 因果化：action 级成败先验
from app import artifacts  # 产物登记册：图片/文件落盘采集
from app.tools_builtin import (
    SYSTEM_PROMPT, PLANNER_PROMPT, REFLECT_PROMPT, REFUSAL_NUDGE,
    HALLUCINATION_NUDGE_HARD,
    build_system_prompt, build_planner_prompt,
    _asserts_specifics, _requires_write, _is_refusal, _session_used_tools, _last_user_text,
    _offload_tool_output, _extract_citable_tokens, PlannerOutput, ReflectOutput,
)
from app.tool_args import parse_tool_args

# ===== 产物登记采集辅助（不影响主流程，全程 try/except 包裹）=====
# 收窄采集：仅「显式落盘文件」的写操作触发产物登记；
# 去掉 code_exec（其输出是脚本/构建产物/执行日志，非交付物），
# 去掉 create_directory（建目录不产生文件）。
_WRITE_ACTIONS = {"write_file", "move_file", "copy_file", "rename_file"}
_PATH_RE = __import__("re").compile(r'([A-Za-z]:\\[^\s"\'<>|]+|/(?:[^/\s"\'<>|]*/)*[^\s"\'<>|]+)')

# 产物格式白名单：只沉淀「真正的交付物」，对齐 WorkBuddy present_files 设计哲学
# —— 只呈现新生成的交付物，不呈现源码 / 中间产物 / 配置 / 日志 / 缓存。
_DELIVERABLE_EXTS = {
    # 文档
    ".docx", ".pdf", ".pptx", ".xlsx", ".xls", ".csv", ".md", ".txt", ".rtf", ".epub",
    # 图片
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff",
    # 视频
    ".mp4", ".webm", ".mov", ".avi", ".mkv", ".m4v",
    # 音频
    ".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac",
    # 网页 / 可交付
    ".html", ".htm",
}
_IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff"}
# 噪声目录：即便命中白名单也跳过（依赖 / 构建 / 缓存 / 版本库 / 工作区）
_SKIP_DIR_PARTS = {"node_modules", ".venv", "__pycache__", ".git", "dist", "build",
                   "target", ".workbuddy", "out", ".cache", "tmp", "temp", ".idea", ".vscode",
                   "workspace", "tool_outputs", "artifacts"}


def _is_deliverable(p: str) -> bool:
    """落盘文件是否值得沉淀为产物（按扩展名 + 所在目录过滤）。"""
    import os as _os
    ext = _os.path.splitext(p)[1].lower()
    if ext not in _DELIVERABLE_EXTS:
        return False
    parts = set(_os.path.normpath(p).split(_os.sep))
    return not (parts & _SKIP_DIR_PARTS)


def _art_reg_image(thread_id: str, tool: str, url: str) -> None:
    try:
        import os as _os
        from urllib.parse import urlparse
        p = urlparse(url)
        name = url.rsplit("/", 1)[-1]
        if p.scheme in ("http", "https"):
            # 远程 URL（如 image_gen 返回的图床地址），无法本地化，直接登记
            artifacts.add(thread_id=thread_id, type="image", name=name, uri=url,
                          source=tool, meta={"tool": tool})
            return
        # 本地路径：/generated/...（web 内）或绝对路径 -> 复制到统一目录
        root = artifacts.DB_PATH.parent
        web = root / "web"
        if url.startswith("/generated/"):
            src = str(web / "generated" / url[len("/generated/"):])
        elif _os.path.isabs(url):
            src = url
        else:
            src = str(root / url.lstrip("/"))
        rel = artifacts.stage_deliverable(src, thread_id, name, "image")
        uri = rel if rel else url
        artifacts.add(thread_id=thread_id, type="image", name=name, uri=uri,
                      source=tool, meta={"tool": tool, "staged": rel is not None})
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)


def _art_reg_file(thread_id: str, tool: str, text: str) -> None:
    try:
        import os as _os
        seen = set()
        for m in _PATH_RE.finditer(text or ""):
            p = m.group(1)
            if p in seen:
                continue
            seen.add(p)
            if not _os.path.exists(p) or not _os.path.isfile(p):
                continue
            if not _is_deliverable(p):
                continue  # 源码 / 配置 / 日志 / 缓存 / 构建中间产物一律不登记
            ext = _os.path.splitext(p)[1].lower()
            atype = "image" if ext in _IMG_EXTS else "file"
            # 复制到统一产物目录，uri 指向副本（原件保留）
            rel = artifacts.stage_deliverable(p, thread_id, _os.path.basename(p), atype)
            uri = rel if rel else p
            artifacts.add(thread_id=thread_id, type=atype, name=_os.path.basename(p), uri=uri,
                          source=tool, meta={"size": _os.path.getsize(p), "ext": ext, "staged": rel is not None})
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)


def _preview_input(msgs: List[Dict[str, Any]], max_each: int = 400) -> str:
    """取最后几条非 system 消息压缩为可读预览，供可视化节点 input 展示。"""
    recent = [m for m in msgs if m.get("role") in ("user", "tool")][-2:]
    if not recent:
        recent = msgs[-1:]
    out: List[str] = []
    for m in recent:
        c = m.get("content", "")
        if isinstance(c, list):
            c = " ".join(str(x.get("text", "")) for x in c if isinstance(x, dict))
        c = str(c)[:max_each]
        out.append(f"[{m.get('role', '?')}] {c}")
    return "\n".join(out)


def build_graph(agent) -> None:
    from app.agent_engine import FORCE_APPROVE  # 延迟导入，避免与 agent_engine 循环
    # 图内每节点 checkpoint 用内存 saver（每步快照，快）；SQLite 持久化只在 _finalize 落盘
    # （避免每步写盘 + 并发锁冲突；重启恢复靠 SQLite，见 _restore_session）
    app = SynapseGraph(state_schema=SynapseState,
                       checkpoint_saver=agent._step_saver)

    # ------------------------------------------------------------------
    # 计划完成度校验（2026-08-28 根治「任务没做完就自己停止」）
    # ------------------------------------------------------------------
    # 原实现里「是否完成」完全由模型决定：llm_node 见到不带 tool_calls 的纯文本
    # 就无条件 done=True（旧 :648），planner 生成的计划只是提示文本，引擎从不校验——
    # 实测 43 次有计划任务中 23 次（53%）漏做步骤仍标记成功。
    # 根治方式：把判定权拿回引擎——plan 存 expect_tools 契约，工具执行即打勾，
    # 收尾时若仍有过期待办步骤则**拦截**（不设 done），强制模型继续。
    def _mark_plan_step(state: SynapseState, tool_name: str) -> None:
        """工具执行成功 → 步骤打勾。

        精确匹配优先（expect_tools 含该工具）；无匹配时**进度式兜位**：给最早的
        待办步骤打勾——planner 的工具预测不可靠（弱模型常态，实测预测 http_get
        实际走 web_fetch，导致已完成步骤被永久判待办、连环误拦截）。放行方向
        的误差（提前打勾）代价远小于拦截方向（误拦 + 强制重做）。
        """
        plan = state.scratchpad.get("plan")
        if not isinstance(plan, list):
            return
        pending = [s for s in plan
                   if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
        if not pending:
            return
        for s in pending:
            if tool_name in (s.get("expect_tools") or []):
                s["done"] = True
                print(f"[plan:{state.thread_id[-8:]}] ✓ {tool_name} → 完成步骤「{s.get('goal','')[:28]}」", flush=True)
                return
        s = pending[0]
        s["done"] = True
        print(f"[plan:{state.thread_id[-8:]}] ✓ {tool_name}（非预测工具，进度式）→ 完成步骤「{s.get('goal','')[:28]}」", flush=True)

    def _mark_plan_by_text(state: SynapseState, text: str) -> None:
        """按任务/结果文本给计划步骤打勾（子图执行路径专用）。

        fan-out 子任务的工具有**跑在子图里**，主图 tool_node 看不到 → 主计划永远
        勾不上 → 收尾门误报"N 步未完成"（实测：5 个工具全跑完了却报 4 步未完成）。
        这里用相关性把子任务文本对回主计划的步骤（goal 命中最高且 >0 者优先，
        全都无关时退回最早待办——与 _mark_plan_step 同一放行优先的取舍）。
        """
        plan = state.scratchpad.get("plan")
        if not isinstance(plan, list) or not text:
            return
        pending = [s for s in plan
                   if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
        if not pending:
            return
        best, best_rel = None, 0.0
        for s in pending:
            rel = retrieval.relevance(s.get("goal", ""), str(text))
            if rel > best_rel:
                best, best_rel = s, rel
        target = best or pending[0]
        target["done"] = True
        print(f"[plan:{state.thread_id[-8:]}] ✓ 子图产出 → 完成步骤"
              f"「{target.get('goal','')[:28]}」(rel={best_rel:.2f})", flush=True)

    async def planner_node(state: SynapseState) -> SynapseState:
        """规划（Plan-and-Execute）：首轮把用户目标拆解为执行计划。

        只处理首轮（历史 user 消息 <= 1 条）；后续轮次沿用已有计划。
        简单任务由模型判定 needed=false 跳过规划（省一次生成）；
        规划失败不阻塞（退化为无计划直接执行）。
        场景硬编码（scene_hint="dialogue"）时直接跳过——零 LLM 判断成本、零漏判。
        """
        if agent.scene_hint == "dialogue":
            print(f"[planner:{state.thread_id[-8:]}] 跳过规划（scene_hint=dialogue）", flush=True)
            return state  # 对话型场景：不规划，直接对话推进（人脑系统1）
        force = state.scratchpad.get("_force_replan")
        if state.scratchpad.get("plan") is not None and not force:
            return state
        user_msgs = [m for m in state.messages if m.get("role") == "user"]
        if len(user_msgs) > 1 and not force:
            return state
        req = (user_msgs[-1].get("content") or "") if user_msgs else ""
        if not req:
            if force:
                req = state.scratchpad.get("_replan_reason") or "（基于当前失败状态重新规划）"
            else:
                return state
        try:
            # 轨迹即经验：注入过往技能/教训记忆，让规划参考"上次怎么做的"
            exps = [m for m in agent._memory.top(6, min_score=2.0) if m["kind"] in ("skill", "lesson")]
            exp_txt = "\n".join(f"- [{m['kind']}] {m['content']}" for m in exps)
            # 突触权重：注入路径健康度（图路由学习——避开高失败率路径）
            from app import synapses
            health_txt = synapses.health_summary()
            # 工具名清单注入 PLANNER_PROMPT：expect_tools 契约要求模型填精确工具名，
            # 只给目录（描述性文本）会让弱模型编造。取注册表真实工具名，按当前激活组过滤。
            _avail = sorted({
                str(spec.name) for spec in agent.registry.list_tools()
                if str(spec.name) and not str(spec.name).startswith("_")
            })
            r = await agent.router.chat(
                [{"role": "system", "content": build_planner_prompt(", ".join(_avail))},
                 {"role": "user", "content": (
                     f"用户请求：{req}\n\n可用工具目录：\n{agent._catalog_prompt(state.thread_id)}"
                     + (f"\n\n以往经验（参考，同类任务可借鉴）：\n{exp_txt}" if exp_txt else "")
                    + (f"\n\n{health_txt}" if health_txt else "")
                    + (f"\n\n⚠ 重规划触发（前次执行连续失败或陷入循环，已强制回到规划）："
                       f"{state.scratchpad.get('_replan_reason','')}。"
                       "请换一套明显不同的策略与工具，不要重复刚才失败的路径；"
                       "优先参考上方『突触路径健康度』里成功率高的工具。" if force else "")
                )}],
                model=agent._active_model(),
            )
            # 结构化输出校验：模型 JSON 漂移 → StructuredOutputError → 可见降级（不再静默吞掉）
            data = validate_json(r.content or "", PlannerOutput)
            steps = []
            if data.needed:
                for s in (data.steps or [])[:6]:
                    if isinstance(s, dict):
                        goal = str(s.get("goal", "")).strip()
                        tool = str(s.get("action", "") or s.get("tool", "")).strip()
                        # expect_tools：计划完成度契约（引擎硬校验用），必须是**真实存在的工具名**。
                        # 模型可能输出字符串而非数组、或编造工具名 → 归一化后按注册表过滤，
                        # 过滤后为空则该步视为"无需工具"（自动完成），不参与拦截，避免弱模型幻觉导致死锁。
                        raw_et = s.get("expect_tools")
                        if isinstance(raw_et, str):
                            raw_et = [raw_et]
                        expect = [
                            str(t).strip() for t in (raw_et or [])
                            if str(t).strip() in _avail
                        ]
                    else:
                        goal = str(s).strip()
                        tool = ""
                        expect = []
                    if goal:
                        # 保留建议工具：执行轮注入"步骤 N：goal（工具：X）"，
                        # 让模型照规划选工具，避免每步重新乱试换工具
                        steps.append({
                            "goal": goal,
                            "tool": tool,          # 自由文本建议（展示用，不参与校验）
                            "expect_tools": expect,  # 结构化契约（引擎校验用）
                            "done": not expect,      # 无需工具的步骤自动视为已完成
                        })
            if steps:
                state.scratchpad["plan"] = steps
                # ③ 预算自适应：计划 N 步 → 步数预算 = max(默认, N × 系数)。
                # 固定预算（如 40）跑一个 20 步的计划必然截断，截断就只能靠续跑救；
                # 与其事后续跑，不如一开始给够（每步通常还需 1 次 llm + 1 次 tool）。
                try:
                    _factor = float(os.environ.get("SA_STEP_BUDGET_FACTOR", "3") or 3)
                    _need = int(len(steps) * _factor)
                    if _need > state.max_steps:
                        print(f"[budget:{state.thread_id[-8:]}] 步数预算自适应 "
                              f"{state.max_steps} → {_need}（计划 {len(steps)} 步 × {_factor:g}）", flush=True)
                        state.max_steps = _need
                except Exception:  # noqa: BLE001 - 预算计算失败保持默认
                    pass
                # 生命周期锚：计划绑定发起请求（见 app/injection.py _block_plan——
                # 无关新请求到达时旧计划自动归档，防旧任务绑架新请求）
                state.scratchpad["plan_origin"] = next(
                    (m.get("content", "") for m in reversed(state.messages)
                     if m.get("role") == "user"), "")
            print(f"[planner:{state.thread_id[-8:]}] needed={bool(steps)} 步骤={len(steps)}", flush=True)
            # U4: 解析可并行子任务组（fan-out）；空/格式非法则忽略，退化串行
            pgs = getattr(data, "parallel_groups", None)
            if isinstance(pgs, list):
                clean = [
                    [str(t).strip() for t in g if isinstance(t, str) and str(t).strip()]
                    for g in pgs if isinstance(g, list)
                ]
                clean = [g for g in clean if g]
                if clean:
                    state.scratchpad["parallel_groups"] = clean
            # 重规划完成：清除强制标志与失败计数，避免反复触发；累加重规划预算
            if force:
                state.scratchpad.pop("_force_replan", None)
                state.scratchpad.pop("_replan_reason", None)
                state.scratchpad.pop("parallel_groups", None)  # U4: 重规划重新决定并行
                state.scratchpad["_tool_fail_streak"] = 0
                state.scratchpad["_replan_count"] = state.scratchpad.get("_replan_count", 0) + 1
            # 节点产出快照：无论是否规划都写入（前端展示"计划 N 步"或"无需规划"，
            # 让规划决策始终可见，而不是只显示节点名）
            state.scratchpad["_node_detail"] = {
                "type": "plan",
                "steps": steps,
                "needed": bool(steps),
            }
        except StructuredOutputError as exc:
            # 漂移可见：记录原因，跳过规划（规划是可选优化，降级不阻塞）
            state.scratchpad.pop("_force_replan", None)
            state.scratchpad.pop("_replan_reason", None)
            state.scratchpad.pop("parallel_groups", None)  # U4: 清空脏并行组
            state.scratchpad["_node_detail"] = {
                "type": "plan", "steps": [], "needed": False,
                "error": f"规划输出结构漂移（{str(exc)[:60]}），已跳过规划",
            }
        except Exception as exc:  # noqa: BLE001 - 规划失败不影响执行
            state.scratchpad.pop("_force_replan", None)
            state.scratchpad.pop("_replan_reason", None)
            state.scratchpad.pop("parallel_groups", None)  # U4: 清空脏并行组
            logger.warning("[planner:%s] 规划失败降级（不阻塞执行）: %s: %s",
                           state.thread_id[-8:], type(exc).__name__, exc)
            # 同级 print：规划降级是"任务退化为无计划执行"的重要信号，仅靠 logger
            # 在默认级别下不可见，曾导致 planner 内部报错被误判为"模型不规划"。
            print(f"[planner:{state.thread_id[-8:]}] ⚠ 规划降级: {type(exc).__name__}: {exc}", flush=True)
        return state

    async def route_planner(state: SynapseState) -> str:
        # U4: 若规划器标注了可并行子任务组，先走 fan_node 并发执行，再回 llm 汇总
        return "fan_node" if state.scratchpad.get("parallel_groups") else "llm_node"

    async def llm_node(state: SynapseState) -> SynapseState:
        state.scratchpad.pop("tool_call", None)  # 清上一轮残留（reject 等场景）
        state.scratchpad.pop("tool_calls", None)  # 并行调用残留同理
        # 反思修订轮：上一次回答被评估出问题 → 注入修订意见（Reflexion）
        reflection = state.scratchpad.pop("reflection_issues", None)
        # 前缀缓存优化（DeepSeek 按前缀命中）：所有「稳态大块」必须集中在最前、
        # 且每轮一致，历史居中，每轮变化的动态注入全部挪到消息末尾。
        # 稳态大块 = system(+规则) + 技能目录 + 工具组目录（三者集稳定，放最前构成
        # 可复用缓存前缀）；历史居中；记忆/计划/经验/捷径等每轮易变内容沉到末尾。
        # 注意：工具的 JSON Schema（tools 参数）排在 messages 之后，前缀一旦在
        # system 后分叉就永不命中——故单条新消息的命中上限由「稳态前缀体量」决定，
        # 真正高命中（60-80%）出现在同 thread 多轮（历史作为相同前缀不断累积）。
        msgs = []
        # msgs[0] = SYSTEM_PROMPT（会话内逐字节稳定，前缀可最大化缓存命中）。
        # V2：环境事实（日期/模型/工作区）由 build_system_prompt 按会话格式化——
        # 同一天 + 同模型内逐字节一致，不破坏「SYSTEM_PROMPT + 技能目录 + 工具目录
        # + 历史」稳定缓存前缀；跨天/切模型时前缀重置一次（本来就该重置）。
        # 规则文本是动态内容（规则增删即变）→ 不拼进 msgs[0]，统一挪到消息末尾注入
        # （见下方「规则注入」块）。
        from datetime import date as _date

        msgs.append({"role": "system", "content": build_system_prompt(
            agent._active_model(), _date.today())})
        # 技能目录（机制层技能意识）：技能集稳定 → 每轮注入固定前缀最前段，
        # 最大化缓存命中（命中后按 1/30 价计费，重发成本极低）。
        # 关键：必须「每轮」注入（不可仅首轮），否则非首轮请求的前缀与首轮不一致，
        # 缓存前缀断裂 → 命中率跌回仅 system 段。
        _skdir = agent._skill_directory()
        if _skdir:
            msgs.append({"role": "system", "content": _skdir})
        # 工具组目录：同样稳态 → 每轮注入固定前缀（早于历史），与技能目录共同
        # 构成可复用缓存前缀。放历史之前，避免被历史分叉切断。
        catalog = agent._catalog_prompt(state.thread_id)
        import hashlib as _hl
        _cat_md5 = _hl.md5(catalog.encode("utf-8")).hexdigest()[:8] if catalog else "EMPTY"
        print(f"[catalog:{state.thread_id[-8:]}] len={len(catalog)} md5={_cat_md5}", flush=True)
        if catalog:
            msgs.append({"role": "system", "content": catalog})
        # —— 历史消息居中：稳定前缀的主体（同 thread 多轮时前缀不断累积），
        # 必须早于所有动态注入 ——
        msgs.extend(state.messages)
        # —— 动态注入管道（统一调度）：memory/plan/hist_summary/experience/
        # m2_shortcut/m3_recall/rules 七类块按注册顺序沉尾注入；相关性门控
        # （参考类 rel>0 才注入）与生命周期（plan 绑定发起请求、无关即归档）
        # 统一收口在 app/injection.py。新增注入源 = 注册一个块，不再改本文件。
        tail_sizes: dict[str, int] = {}  # T0 遥测：各动态尾巴段 char 数
        from app.injection import apply_injections
        tail_sizes.update(apply_injections(agent, state, msgs))
        # 异常序列检测注入：命中循环模式时提示换路（注入后清除，避免持续占用上下文）
        if state.scratchpad.get("anomaly_warning"):
            msgs.append({"role": "system", "content": "⚠ " + state.scratchpad.pop("anomaly_warning")})
        # 探索收编注入：读/检索达阈值 → 引导把剩余探索打包进 parallel_delegate 子代理
        # （子代理独立上下文，主对话只收结论报告；注入后清除）
        if state.scratchpad.get("explore_nudge"):
            msgs.append({"role": "system", "content": "⚠ " + state.scratchpad.pop("explore_nudge")})
        # U2: 客观验证门拦截到的问题 → 注入让 LLM 修正后重试（注入后清除）
        if state.scratchpad.get("verify_warnings"):
            vw = "; ".join(state.scratchpad.pop("verify_warnings"))
            msgs.append({"role": "system", "content":
                         "⚠ 上一工具产出未通过客观校验：" + vw +
                         "。请修正参数/方法后重试，或换用其它工具。"})
        # ① 重复调用改道：同工具 + 同参数连打 ≥3 次 = 死循环（弱模型最常见的步数黑洞）。
        # 只在同一签名上触发一次，避免自己变成新的循环。
        _sigs = state.scratchpad.get("_recent_tool_sigs") or []
        if len(_sigs) >= 3 and _sigs[-1] == _sigs[-2] == _sigs[-3] \
                and state.scratchpad.get("_dup_sig") != _sigs[-1]:
            state.scratchpad["_dup_sig"] = _sigs[-1]
            _dup_tool = _sigs[-1].split("|", 1)[0]
            state.scratchpad.setdefault("_engine_warns", []).append(
                f"引擎拦截：{_dup_tool} 已用相同参数连续调用 3 次，已要求换思路")
            print(f"[dup:{state.thread_id[-8:]}] 重复调用检测命中 {_dup_tool}，注入改道提示", flush=True)
            msgs.append({"role": "system", "content": (
                f"⚠ 你已经用**完全相同的参数**连续调用 {_dup_tool} 三次——再调一次也不会有新结果。\n"
                "立刻改道：① 换参数（更精确的关键词/路径/范围）；② 换工具；③ 如果已有足够信息，"
                "直接给出阶段性结论，不要继续探索。")})
        # ② 剩余步数提示：末段预算显式告知，让模型自己收敛（弱模型尤其吃这一套）。
        # 只注入一次，避免每步重复占用上下文。
        try:
            # 阈值按"剩余步数"算（不是百分比）：小预算下 llm_node 实际只会跑到
            # max_steps-1 步，百分比阈值永远够不着，提示形同虚设。
            _left = state.max_steps - state.step_count
            if _left > 0 and _left <= max(2, int(state.max_steps * 0.3)) \
                    and not state.scratchpad.get("_step_budget_hinted"):
                state.scratchpad["_step_budget_hinted"] = True
                print(f"[budget:{state.thread_id[-8:]}] 剩余步数提示：还剩 {_left} 步", flush=True)
                msgs.append({"role": "system", "content": (
                    f"⚠ 本轮执行预算只剩 {_left} 步（上限 {state.max_steps}）。"
                    "请立刻收敛：优先产出已有进展的阶段性结论，不要再开启新的探索分支；"
                    "确实还没做完的部分，说明清楚还差什么（用户可回复「继续」从断点续跑）。")})
        except Exception:  # noqa: BLE001 - 预算提示失败不影响主流程
            pass
        if reflection:
            msgs.append({
                "role": "system",
                "content": "上次回答被评估出以下问题，请针对性修订后直接给出完整的新回答：\n"
                           + "\n".join(f"- {i}" for i in reflection),
            })
        # 写承诺门：上一轮被拦截（该写未写）→ 注入纠正提示，迫使模型先执行写操作
        if state.scratchpad.get("_write_commit_pending"):
            state.scratchpad.pop("_write_commit_pending")
            _hint = ""
            plan = state.scratchpad.get("plan")
            if isinstance(plan, list):
                # 2026-08-28 修正：原按 `s["tool"]` 取值，但那是 planner 输出的自由文本
                # （如"用 write_file 写文件"），拼进提示语义混乱。改用结构化契约 expect_tools
                # （真实工具名数组），写承诺门的提示才指向可执行的具体工具。
                _wt = [t for s in plan if isinstance(s, dict)
                       for t in (s.get("expect_tools") or [])]
                if _wt:
                    _hint = f"（计划建议的写工具：{', '.join(sorted(set(_wt)))}）"
            msgs.append({"role": "system", "content":
                         "（引擎提醒）此请求需要执行写/状态变更操作，但你上一轮没有调用任何写工具就准备收尾。"
                         "请立即调用正确的写工具完成操作，确认成功后再做总结。" + _hint})
        # U4: 并行子任务结果汇总注入（fan_node 已完成并发执行，这里让 LLM 直接整合）
        pr = state.scratchpad.get("_parallel_results")
        if pr:
            pr_text = "\n\n".join(pr)
            msgs.append({"role": "system", "content":
                         "以下并行子任务已完成，请据此直接整合出最终答复（不要重复执行子任务）：\n" + pr_text})
            state.scratchpad.pop("_parallel_results", None)
        if tail_sizes:
            _ts = " ".join(f"{k}={v}" for k, v in tail_sizes.items())
            _p0 = len(msgs[0].get("content", "")) if msgs else 0
            _p1 = len(msgs[1].get("content", "")) if len(msgs) > 1 else 0
            _p2 = len(msgs[2].get("content", "")) if len(msgs) > 2 else 0
            print(f"[tail_sizes:{state.thread_id[-8:]}] {_ts} | total_dynamic={sum(tail_sizes.values())} | prefix sys={_p0} skillcat={_p1} toolcat={_p2}", flush=True)
        import hashlib as _hl, json as _json
        def _md5(s): return _hl.md5(str(s).encode("utf-8")).hexdigest()[:8]
        _prefix_blob = (msgs[0].get("content", "") if msgs else "") + (msgs[1].get("content", "") if len(msgs) > 1 else "") + (msgs[2].get("content", "") if len(msgs) > 2 else "")
        _hist_blob = _json.dumps(state.messages, ensure_ascii=False)
        _hist_head_blob = _json.dumps(state.messages[:24], ensure_ascii=False)  # 锚头（frozen anchor=12轮×2）
        _tools_blob = _json.dumps(agent._build_tools(state.thread_id), ensure_ascii=False)
        print(f"[preq:{state.thread_id[-8:]}] prefix_md5={_md5(_prefix_blob)} hist_head_md5={_md5(_hist_head_blob)} hist_md5={_md5(_hist_blob)} hist_len={len(_hist_blob)} tools_md5={_md5(_tools_blob)} tools_len={len(_tools_blob)}", flush=True)
        cb = agent._stream_cb_ctx.get()
        if state.scratchpad.get("_subgraph"):
            cb = None  # 子图运行：不向上层主图 SSE 抛 token（避免污染主对话流）
        # token 预算监控：超限 → 渐进压缩旧历史（摘要替换），防止长链任务上下文膨胀
        if not state.scratchpad.get("_subgraph"):
            msgs = await session_io.maybe_compress_budget(agent, state, msgs)
            _c = state.scratchpad.pop("_last_compress", None)
            if _c:
                # 压缩可视化：node_end 的 detail 带压缩信息（前端 Trace 面板展示徽标）
                state.scratchpad["_node_detail"] = {"context_compressed": _c}
        # 发送边界最后护栏：强制 function-calling 配对不变量。并行调用 + 审批/中断
        # 恢复可能留下半配对历史（assistant(tool_calls) 后只跟部分 tool 响应），
        # 历史压缩边界也可能切出孤立 tool 消息——任何不配对都会让 LLM 返回 400，
        # 此处统一修复（剥离不完整的 tool_calls / 丢弃孤立 tool 消息），保证可发送。
        msgs = session_io.repair_tool_pairs(msgs)
        # 生成（含拒绝检测纠正循环）：模型短句拒绝且未尝试工具 → 注入纠正提示重答一次
        # （机制层兜底 LLM 的"有工具却说做不到"默认行为；提示词只留通用原则）
        _m = agent._active_model()
        for _attempt in range(3):
            _t0 = time.time()
            if cb:
                # 流式：最终回答轮 token 实时上抛；工具调用轮只在 adapter 内聚合、不流式
                result = await agent.router.stream_chat(
                    msgs, model=_m,
                    tools=agent._build_tools(state.thread_id),
                    on_token=cb,
                )
            else:
                result = await agent.router.chat(
                    msgs, model=_m,
                    tools=agent._build_tools(state.thread_id)
                )
            # 记录本轮实际使用的模型（供 node_end 透传到前端计费，避免事后按 UI 选中模型误算）
            state.scratchpad["_last_model"] = _m
            if result.usage:
                state.scratchpad["last_usage"] = result.usage
                _u = result.usage
                _t = (_u.get("total_tokens") or
                      (_u.get("prompt_tokens", 0) + _u.get("completion_tokens", 0)) or 0)
                # 整轮累计 token（真实 LLM A/B 用），非单次调用
                state.scratchpad["total_tokens"] = state.scratchpad.get("total_tokens", 0) + (_t or 0)
                # token 预算熔断（显式 circuit breaker，非静默降级）：超限即终止本轮
                # 任务，final_node 如实告知用户。0/未设 = 不限制。
                _budget = int(os.environ.get("SA_MAX_TASK_TOKENS", "0") or 0)
                if (_budget > 0 and state.scratchpad["total_tokens"] > _budget
                        and not state.scratchpad.get("_budget_hit")):
                    state.scratchpad["_budget_hit"] = True
                    state.scratchpad["done"] = True
                    print(f"[budget:{state.thread_id[-8:]}] token 预算熔断："
                          f"{state.scratchpad['total_tokens']} > {_budget}，本轮任务终止", flush=True)
                # 缓存命中遥测：累计输入 token 与命中缓存的输入 token（跨轮），供命中率计算
                _cr = (_u.get("cache_read_tokens") or _u.get("prompt_cache_hit_tokens")
                       or (_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                _ci = (_u.get("cache_creation_tokens") or _u.get("cache_creation_input_tokens") or 0)
                _pin = _u.get("prompt_tokens") or 0
                state.scratchpad["cache_read_tokens"] = state.scratchpad.get("cache_read_tokens", 0) + (_cr or 0)
                state.scratchpad["cache_creation_tokens"] = state.scratchpad.get("cache_creation_tokens", 0) + (_ci or 0)
                state.scratchpad["input_tokens"] = state.scratchpad.get("input_tokens", 0) + (_pin or 0)
                # 可视化：节点详情抽屉的「输入预览」（最近 user/tool 消息，有界截断）
                state.scratchpad["last_input"] = _preview_input(msgs)
                _u = result.usage
                _hr = (state.scratchpad.get("cache_read_tokens", 0) / state.scratchpad["input_tokens"]
                       if state.scratchpad.get("input_tokens") else 0.0)
                print(f"[llm:{state.thread_id[-8:]}] {agent._active_model()} in={_u.get('prompt_tokens')} "
                      f"out={_u.get('completion_tokens')} 命中={state.scratchpad.get('cache_read_tokens', 0)} "
                      f"命中率={round(_hr, 4)} 耗时={time.time() - _t0:.1f}s "
                      f"step={state.step_count}", flush=True)
            cleaned, thoughts = agent._cot.extract(result.content)
            # 推理模型的 reasoning_content（独立思考通道）优先于 content 内嵌 <thought>
            if result.reasoning:
                thoughts = [result.reasoning] + thoughts
            if thoughts:
                state.scratchpad.setdefault("thinking_logs", []).extend(thoughts)
            # 推理模型协议：assistant 消息必须回传 reasoning_content，否则下次请求 400
            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": cleaned}
            if result.reasoning:
                assistant_msg["reasoning_content"] = result.reasoning
            if result.tool_calls:
                # 并行工具调用（B）：保留全部 tool_calls 整批执行——
                # 此前只取首个串行，多工具场景每轮浪费一次 LLM 往返。
                # 协议：assistant 声明全部调用，tool_node 按序并行执行后
                # 每条调用 append 对应 role=tool 消息（含失败也 append，保证配对）。
                calls = []
                _kept_raw = []
                for tc in result.tool_calls:
                    fn = tc["function"]
                    # 空名 tool_call 过滤（provider 怪癖：minimax/openrouter 偶发在
                    # 并行调用里混入 function.name 为空的畸形调用——执行报
                    # "Unknown tool ''"，弱模型见报错后反复重发同样畸形调用，
                    # 实测一轮"看代码"任务被烧掉 18 步直至步数熔断）
                    if not (fn.get("name") or "").strip():
                        state.scratchpad.setdefault("_engine_warns", []).append(
                            "引擎过滤：丢弃空名工具调用（provider 畸形输出）")
                        continue
                    _kept_raw.append(tc)
                    # 模型产出的 arguments 可能截断/非法（如 max_tokens 截断长参数），
                    # 防御式解析：失败回退空参数 + 告警，保留调用让工具执行报错、模型自愈
                    _args, _warn = parse_tool_args(fn["arguments"], fn["name"])
                    if _warn:
                        state.scratchpad.setdefault("_engine_warns", []).append(_warn)
                    calls.append({
                        "action": fn["name"],
                        "args": _args,
                        "id": tc["id"],
                    })
                # 无损兜底：模型请求了未注入 Schema 但注册表存在的工具 → 自动激活其所属组、
                # 重发本轮 chat（带新 tools），模型下一轮即可见并调用——不丢工具、不报错。
                # 仅在 active_groups 已收窄时生效；enable_tool_group 本身不受此约束。
                if agent.active_groups is not None:
                    visible = {t["function"]["name"] for t in agent._build_tools(state.thread_id)}
                    missing_groups = set()
                    for c in calls:
                        if c["action"] == "enable_tool_group":
                            continue
                        if c["action"] not in visible:
                            src = agent.registry.tool_source(c["action"])
                            if src:
                                missing_groups.add(src)
                    if missing_groups:
                        agent.active_groups |= missing_groups
                        state.scratchpad.setdefault("_engine_warns", []).append(
                            f"引擎自动激活工具组 {sorted(missing_groups)}（模型请求了未加载工具）")
                        continue  # 重发本轮 chat，带新 tools（模型可见后即可调用）
                state.scratchpad["tool_calls"] = calls
                # 记录 action 级"选择"边（中性计数，供突触权重统计候选分布）
                if not state.scratchpad.get("_subgraph"):
                    for c in calls:
                        try:
                            synapses.record("llm_node", f"action:{c['action']}", neutral=True)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
                assistant_msg["tool_calls"] = _kept_raw  # 过滤后的声明（与 role=tool 回包严格配对）
                # 可视化：节点详情抽屉的「LLM 决策输出」（回复摘要 + 调用的工具）
                _out_parts = []
                if cleaned:
                    _out_parts.append(cleaned[:700])
                if calls:
                    _out_parts.append("🔧 调用: " + ", ".join(c["action"] for c in calls))
                state.scratchpad["last_output"] = "\n".join(_out_parts) if _out_parts else "(空响应)"
                # 思考+工具模式：工具调用轮必须在后续所有请求回传 reasoning_content，
                # 否则 DeepSeek / Kimi / GLM 等返回 400。优先用模型返回的 reasoning；
                # 若模型当轮未返回 reasoning（罕见），回退到本轮回提取的 CoT（thoughts）；
                # 仍为空则补占位——**必须保证工具轮消息始终带 reasoning_content**，
                # 否则历史经 repair_tool_pairs 剥离 tool_calls 后会丢失回传义务，
                # 下一轮直接 400（"reasoning_content in the thinking mode must be passed back"）。
                if not assistant_msg.get("reasoning_content"):
                    assistant_msg["reasoning_content"] = (
                        "".join(thoughts) if thoughts else _REASONING_FALLBACK
                    )
                break
            # 收尾质量统一守门（机制层，单道门）：拒绝 / 事实无证据 / 计划未完 / 未引用工具结果 /
            # 泄露工具输出 五类问题合并检查、合并一条 nudge、共享一个重试预算
            # （_QUALITY_NUDGE_LIMIT），不再各自独占 LLM 轮次（旧实现 5 门串行，range(3)
            # 轮次常被门抢占导致模型没机会改内容、产出半修残稿）。预算用尽对仍失败项打标放行。
            _q = _answer_quality_gate(state, cleaned)
            if _q is not None:
                if "nudge" in _q:
                    state.scratchpad.setdefault("_engine_warns", []).append(
                        "引擎拦截：收尾回答质量未达标（" + ", ".join(_q["issues"]) + "），已要求重写")
                    msgs.append({"role": "system", "content": _q["nudge"]})
                    continue
                # 共享预算用尽：对仍失败项打标放行，绝不静默假装可信
                for _k, _v in _q.get("tags", {}).items():
                    state.scratchpad[_k] = _v
                state.scratchpad.setdefault("_engine_warns", []).append(
                    "引擎提示：收尾质量拦截配额用尽，放行（" + ", ".join(_q["issues"]) + "）")
            state.scratchpad["done"] = True
            break
        # 迭代耗尽兜底：3 次全被门拦截（continue 耗尽 range）时，最后一次回答
        # 已是各门"配额用尽放行"的可用产出——若不设 done，route_llm 走 __END__
        # 绕过 final_node → reply=None 且答案丢失（实测 P2d：plan×2 + cite×1）。
        # 工具调用路径经 break 走到此处时 tool_calls 已设置，不受影响。
        if not state.scratchpad.get("tool_calls"):
            state.scratchpad["done"] = True
        state.messages.append(assistant_msg)
        return state

    async def route_llm(state: SynapseState) -> str:
        calls = state.scratchpad.get("tool_calls")
        call = state.scratchpad.get("tool_call")
        # U4: 子图（fan-out 并行子任务）禁用人工挂起——敏感工具也直接执行，避免卡死主图
        if state.scratchpad.get("_subgraph"):
            if calls or call:
                return "tool_node"
            return "reflect_node" if state.scratchpad.get("done") else "__END__"
        if calls:
            # 并行工具调用：全部无需审批 → 整批并行；含任一需审批 → 退化为
            # 串行逐个（首个走审批路径，执行完剩的在下一轮 llm 由模型继续）
            pending: List[Dict[str, Any]] = list(calls)
            needs_approval = False
            for c in pending:
                if c["action"] in FORCE_APPROVE or c["action"] in agent.sensitive:
                    needs_approval = True
                    break
                if c["action"] == "load_skill":
                    _args = c.get("args") or {}
                    _sk = skills_lib.get_skill(str(_args.get("skill_name") or "")) if _args.get("skill_name") else None
                    if _sk is not None and _sk.trust == "thirdparty":
                        needs_approval = True
                        break
            if not needs_approval:
                return "tool_node"
            state.scratchpad["tool_call"] = pending[0]  # 首个走既有审批/串行路径
            state.scratchpad["tool_calls"] = pending[1:]  # 剩余保留，后续轮次继续
        if call or state.scratchpad.get("tool_call"):
            call = call or state.scratchpad["tool_call"]
            # 强制审批：跨实例 A2A 委派无论全局 HITL 模式都先挂起等人确认
            if call["action"] in FORCE_APPROVE:
                return "approval_node"
            # 强制审批：加载第三方技能（frontmatter trust=thirdparty）——Snyk 报告
            # 13.4% 技能含关键级缺陷、76 个恶意载荷；外部内容不可盲信，full 模式也不绕过
            if call["action"] == "load_skill":
                args = call.get("args") or {}
                sk = skills_lib.get_skill(str(args.get("skill_name") or "")) if args.get("skill_name") else None
                if sk is not None and sk.trust == "thirdparty":
                    return "approval_node"
            if agent.hitl_mode == "full":
                return "tool_node"  # 完全控制：免审批，直接执行
            if agent.hitl_mode == "strict":
                return "approval_node"  # 始终审批：任何工具都先挂起
            # default：仅敏感（写类）工具走人工审批
            return "approval_node" if call["action"] in agent.sensitive else "tool_node"
        # 写承诺门（机制层，非提示词特例）：本请求需执行写操作但运行至今未成功调过
        # 任何写工具 → 不收尾，bounded 退回 llm 注入纠正提示，迫使模型先执行写操作。
        # 超限仍不满足则放行收尾（交给既有 credit 归因学习 unfinished，不无限循环）。
        if (agent.enable_write_commit
                and not state.scratchpad.get("_subgraph")
                and not state.scratchpad.get("_write_tools_called")):
            if _requires_write(state, agent.sensitive):
                _att = state.scratchpad.get("_write_commit_attempts", 0)
                if _att < agent.max_write_commits:
                    state.scratchpad["_write_commit_pending"] = True
                    state.scratchpad["_write_commit_attempts"] = _att + 1
                    state.scratchpad.setdefault("_engine_warns", []).append(
                        "引擎提醒：请求需执行写操作，但当前运行尚未调用任何写工具，已引导先执行")
                    return "llm_node"
                # 超限：放行收尾，credit 会标 unfinished（既有归因学习）
                # Learnable Synapse Graph M1 · D3 决策点：超限后 retry 还是 give_up（受开关保护）
                if agent.enable_synapse_routing:
                    _rec = synapses.best_choice("D3", ["retry", "give_up"])
                    if _rec == "retry":
                        _hard_cap = agent.max_write_commits + 2
                        if _att < _hard_cap:
                            state.scratchpad.setdefault("_decisions_taken", []).append(("D3", "retry"))
                            state.scratchpad["_write_commit_pending"] = True
                            state.scratchpad["_write_commit_attempts"] = _att + 1
                            state.scratchpad.setdefault("_engine_warns", []).append(
                                "引擎提醒：写承诺门超限，但学习层建议再试一次（历史同类任务重试多成功）")
                            logger.info("[synapse:D3] give_up→retry override, route=llm_node (learned: retry preferred)")
                            return "llm_node"
                    # 走到这里的都是 give_up（默认或超硬帽回落）：记录实际选择
                    state.scratchpad.setdefault("_decisions_taken", []).append(("D3", "give_up"))
        # Learnable Synapse Graph M1 · D1 决策点：done 后 reflect 还是 end。
        # 默认 end（冷启动/无信用数据先收尾、不反思，直接省掉 Reflexion 轮，token -30%+）；
        # 仅当历史强证 reflect 更优时切到 reflect（滞回+冷却保护，见 best_choice）。
        if state.scratchpad.get("done"):
            if agent.enable_synapse_routing:
                _rec = synapses.best_choice("D1", ["reflect", "end"])
                # S3 接线补全：记录实际选择（含默认 end）——决策信用双向记账的
                # 数据来源；不记录则 credit 侧永远学不到 ok 样本（曾致 M1 全程失联）
                state.scratchpad.setdefault("_decisions_taken", []).append(
                    ("D1", "reflect" if _rec == "reflect" else "end"))
                if _rec == "reflect":
                    logger.info("[synapse:D1] route=reflect_node (learned: reflect preferred)")
                    return "reflect_node"
                # _rec 为 None（无数据/优势不足/冷却中）或 "end"（学得 end 恰为默认）→ 默认 end：收尾不反思。
                # 注意必须经 final_node 收尾（它负责把 messages[-1] 组装成 final_output）——
                # 直达 __END__ 会跳过 final_node，API reply 恒 None + plan_incomplete 告知失效
                #（M1-M3 开启后才暴露的回归，测试波 m1wave-probe 实测复现）。
                logger.info(f"[synapse:D1] route=final_node (default=end, rec={_rec})")
                return "final_node"
            # 灰度关闭：保持原静态行为（done 后仍走反思，作为对照基线）
            return "reflect_node"
        return "__END__"

    async def reflect_node(state: SynapseState) -> SynapseState:
        """反思（Reflexion）：复杂任务对最终候选回答做质量评估。

        简单任务（未用工具且步数少）直接放行，不浪费评估轮；
        发现问题则写 reflection_issues → 路由回 llm_node 修订（上限 max_reflections）。

        全局循环预算互斥：正在重规划时跳过反思，避免嵌套叠加导致无限修补。
        """
        count = state.scratchpad.get("reflection_count", 0) + 1
        state.scratchpad["reflection_count"] = count
        tools_used = state.scratchpad.get("tools_used") or []
        candidate = (state.messages[-1].get("content") or "") if state.messages else ""
        # 全局循环预算互斥：如果已经触发过重规划，跳过反思（避免嵌套循环）
        if state.scratchpad.get("_replan_count", 0) > 0:
            state.scratchpad.pop("reflection_issues", None)
            return state
        if (not tools_used and state.step_count < 3) or not candidate or count > agent.max_reflections:
            state.scratchpad.pop("reflection_issues", None)
            return state
        user_req = next(
            (m.get("content", "") for m in reversed(state.messages) if m.get("role") == "user"),
            "",
        )
        issues: List[str] = []
        try:
            r = await agent.router.chat(
                [{"role": "system", "content": REFLECT_PROMPT},
                 {"role": "user", "content": f"用户请求：{user_req}\n\n助手回答：{candidate[:1500]}"}],
                model=agent._active_model(),
            )
            # 结构化输出校验：漂移 → 视为"未发现问题"放行（评估是质量把关，不阻塞任务）
            data = validate_json(r.content or "", ReflectOutput)
            if not data.ok:
                issues = [str(i) for i in (data.issues or [])][:4]
        except StructuredOutputError:
            issues = []  # 评估器输出漂移：放行（不误判为需要回炉）
        except Exception:  # noqa: BLE001 - 评估失败放行，不阻塞任务
            issues = []
        if issues:
            state.scratchpad["reflection_issues"] = issues
        else:
            state.scratchpad.pop("reflection_issues", None)
        return state

    async def route_reflect(state: SynapseState) -> str:
        if state.scratchpad.get("reflection_issues"):
            # Learnable Synapse Graph M1 · D2 决策点：修订 or 放行（受开关保护）
            # 默认回炉修订；历史证明"放行更好"且样本充足时跳过修订直接放行
            if agent.enable_synapse_routing:
                _rec = synapses.best_choice("D2", ["revise", "pass"])
                if _rec == "pass":
                    state.scratchpad.setdefault("_decisions_taken", []).append(("D2", "pass"))
                    state.scratchpad.pop("reflection_issues", None)
                    logger.info("[synapse:D2] rework→final_node override (learned: pass preferred)")
                    return "final_node"
                state.scratchpad.setdefault("_decisions_taken", []).append(("D2", "revise"))
            return "llm_node"  # 回炉修订
        return "final_node"

    async def tool_node(state: SynapseState) -> SynapseState:
        calls = state.scratchpad.pop("tool_calls", None)
        single = state.scratchpad.pop("tool_call", None)
        if not calls and not single:
            return state
        if calls:
            # 并行工具调用：使用隔离容器避免并发写冲突，gather 后批量合并到 state
            results = []
            async def _exec_isolated(call: Dict[str, Any]) -> Dict[str, Any]:
                """在隔离容器中执行单个工具调用，返回结果快照。"""
                import copy
                # 创建 state 的浅拷贝用于并发执行，避免直接修改共享 state
                local_state = copy.copy(state)
                local_state.messages = list(state.messages)  # 独立的消息列表副本
                # scratchpad 必须 deepcopy：嵌套可变值（plan 等列表/字典）若共享引用，
                # 并行分支会互相污染（浅 dict 拷贝只断开顶层）
                local_state.scratchpad = copy.deepcopy(state.scratchpad)
                # 列表型累加器（tools_used 等）断开共享引用并重置为空，
                # 仅收集本并发单元的执行结果，合并时再累加到主 state（防并行互相覆盖丢失）
                _LIST_KEYS = ("tools_used", "tool_calls_log", "generated_images",
                              "skills_used", "_write_tools_called")
                for _k in _LIST_KEYS:
                    if _k in local_state.scratchpad:
                        local_state.scratchpad[_k] = []
                await _exec_one(local_state, call)
                return {
                    "messages": local_state.messages[len(state.messages):],  # 新增的消息
                    "scratchpad_updates": {k: v for k, v in local_state.scratchpad.items()
                                          if k not in state.scratchpad or state.scratchpad[k] != v},
                }
            # 并发执行所有工具调用
            results = await asyncio.gather(*[_exec_isolated(c) for c in calls])
            # 批量合并结果到主 state（保持消息顺序）
            for r in results:
                state.messages.extend(r["messages"])
                # 列表型字段累加，其余直接覆盖（避免并行多工具只记录末次）
                upd = r["scratchpad_updates"]
                _LIST_KEYS = ("tools_used", "tool_calls_log", "generated_images",
                              "skills_used", "_write_tools_called")
                for _k in _LIST_KEYS:
                    if _k in upd:
                        state.scratchpad.setdefault(_k, []).extend(upd.pop(_k))
                state.scratchpad.update(upd)
            return state
        # 串行退化路径：执行单个工具调用，保留剩余的 tool_calls（如果有）
        await _exec_one(state, single)
        return state

    async def _exec_one(state: SynapseState, call: Dict[str, Any]) -> SynapseState:
        """执行单个工具调用（并行批次与串行路径共用）。"""
        # 元工具：激活工具组（动态加载——下一轮 llm 请求自动注入该组 Schema）
        if call["action"] == "enable_tool_group":
            group = str(call.get("args", {}).get("group", ""))
            agent.active_groups = (agent.active_groups or set()) | {group}
            state.messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": f"已激活工具组「{group}」，现在可以直接调用该组的工具了。",
            })
            return state
        args = dict(call.get("args", {}))
        # 机制徽标：load_skill 命中时记录技能名（前端回合 meta 展示技能使用）
        if call["action"] == "load_skill":
            _sk_name = args.get("skill_name") or args.get("name") or "?"
            state.scratchpad.setdefault("skills_used", []).append(_sk_name)
            print(f"[skill:{state.thread_id[-8:]}] 加载技能 {_sk_name}", flush=True)
        lock = state.scratchpad.get("_stop_lock") or agent._tool_stop_locks.get(state.thread_id)  # U4: 失败硬锁（per-state 优先，per-thread 隔离）
        note = state.scratchpad.pop("approval_note", None)  # 人类修正意见（dict 时覆盖参数）
        if isinstance(note, dict):
            args.update(note)
        # 失败止损硬锁：同工具连续失败 ≥3 次后被引擎锁定，后续调用直接拒绝执行（不再让模型反复猜）
        _t0 = time.time()
        # 工具结果短 TTL 缓存（机制层）：同工具+同参数的只读调用在 TTL 内直接回缓存，
        # 砍掉"分页回读同一段/重复检索"类空转轮。只缓存成功且非写类/非执行类/非委派类/
        # 非生图类结果；SA_TOOL_CACHE_TTL=0 关闭。
        _cacheable = (agent._tool_cache_ttl > 0 and not lock
                      and call["action"] not in _TOOL_CACHE_NO
                      and "image" not in call["action"].lower()
                      and not _is_write_action(call["action"], agent.sensitive))
        _ck = f"{call['action']}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        _hit = None
        if _cacheable:
            _hit = agent._tool_cache.get(_ck)
            if _hit is not None and _hit[0] <= time.time():
                agent._tool_cache.pop(_ck, None)  # 过期惰性清除
                _hit = None
            if _hit is not None:
                result = _hit[1]
                _dur = 0.0
                state.scratchpad["_tool_cache_hits"] = state.scratchpad.get("_tool_cache_hits", 0) + 1
                print(f"[tool:{state.thread_id[-8:]}] {call['action']} ⟲ TTL缓存命中", flush=True)
        if _hit is None:
            if lock and call["action"] == lock:
                result = ToolResult(
                    ok=False, name=call["action"],
                    error=(f"工具「{call['action']}」已连续失败 3 次被引擎锁定，本次调用未执行。"
                           "请立即停止调用该工具：换用其它工具/策略，或直接向用户说明无法完成。"))
            else:
                result = await agent.registry.acall(call["action"], **args)
            _dur = time.time() - _t0
            if _cacheable and result.ok:
                if len(agent._tool_cache) > 400:
                    agent._tool_cache.clear()  # 容量护栏：TTL 本就短，整体清空最简单
                agent._tool_cache[_ck] = (time.time() + agent._tool_cache_ttl, result)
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
                        state.scratchpad.setdefault("_a2a_delegations", []).append(_dlg)
                except Exception:  # noqa: BLE001 - 取转录失败不影响主流程
                    _dlg = None
                # 就地剥离标记，避免标记残留在工具消息里糊给模型
                result.result = _A2A_DLG_RE.sub("", result.result).strip()
        print(f"[tool:{state.thread_id[-8:]}] {call['action']} {'✓' if result.ok else '✗'} {_dur:.2f}s"
              + (f" 错误={str(result.error)[:70]}" if not result.ok else ""), flush=True)
        # 突触因果化：记录 action→llm_node 成败边（供 llm_node 因果阻断确认差的工具）。
        # 模块级全局 dict + 锁，并行隔离子图调用亦安全（不依赖 state 副本）。
        try:
            synapses.record(f"action:{result.name}", "llm_node",
                            ok=result.ok, duration_ms=_dur * 1000)
        except Exception as exc:  # noqa: BLE001 - 记账失败不影响工具执行
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        # 收集工具结果里落盘的图片 URL（/generated/...）→ 消息 images 字段，前端直接渲染画廊
        if result.ok:
            _res_txt = str(result.result)
            _imgs = extract_image_urls(_res_txt)
            if _imgs:
                state.scratchpad.setdefault("generated_images", []).extend(_imgs)
                for _u in _imgs:
                    _art_reg_image(state.thread_id, result.name, _u)
            # 产物登记：落盘文件（write_file/code_exec 等）
            if result.name in _WRITE_ACTIONS:
                _art_reg_file(state.thread_id, result.name, _res_txt)
        # 评测指标：逐次工具调用明细（成功/失败 + 错误），供 eval 统计「工具调用成功率」
        state.scratchpad.setdefault("tool_calls_log", []).append({
            "name": result.name, "ok": result.ok,
            "error": result.error if not result.ok else None,
            "args_key": _args_key(args),
        })
        state.scratchpad["last_tool_call"] = {
            "name": result.name, "args": args, "ok": result.ok,
            "error": result.error if not result.ok else None,
        }
        # U1: 维护会话级连续失败计数，供 route_tool 决定是否改走 planner 重规划
        if result.ok:
            state.scratchpad["_tool_fail_streak"] = 0
        else:
            state.scratchpad["_tool_fail_streak"] = state.scratchpad.get("_tool_fail_streak", 0) + 1
            state.scratchpad["_last_failed_tool"] = result.name
        if result.ok:
            # ① 重复调用检测（步数浪费治理）：记录调用签名（工具名 + 规范化参数），
            # llm_node 据此识别"同工具同参数连打"的死循环并强制改道。TTL 缓存已经
            # 让重复调用不花 token，但**仍然烧步数**——步数是长任务最紧的资源。
            try:
                _args = {k: str(v) for k, v in (call.get("args") or {}).items()}
                _sig = result.name + "|" + "|".join(f"{k}={_args[k]}" for k in sorted(_args))
            except Exception:  # noqa: BLE001
                _sig = result.name
            _recent = state.scratchpad.setdefault("_recent_tool_sigs", [])
            _recent.append(_sig)
            del _recent[:-6]
            # 换路成功（非锁定工具调用成功）→ 解除失败止损锁
            if lock and call["action"] != lock:
                state.scratchpad["_stop_lock"] = None
                if not state.scratchpad.get("_subgraph"):  # 子图：只清 per-state 锁，不碰共享字段
                    agent._tool_stop_locks.pop(state.thread_id, None)
            text = str(result.result)
            # 大结果工具放大截断：filesystem 来源（目录/文件列表天然大）上限 4000，
            # 避免反复分批读取烧 token；按 source 匹配——该来源新增工具自动生效
            limit = agent.max_tool_result_chars
            spec = agent.registry.get(call["action"])
            if spec and spec.source == "filesystem":
                limit = max(limit, 4000)
            elif call["action"] in ("load_skill", "read_skill_file", "find_skill", "list_skills"):
                # 技能内容（L1/L2）应完整注入上下文：对齐 Anthropic Agent Skills 标准，
                # SKILL.md 正文与 references 模板是流程指令，不应被 800 字符阈值离线化
                # （否则弱模型不会 read_tool_output 取回而卡死）。提高上限到 30000。
                limit = max(limit, 30000)
            if len(text) > limit:
                if call["action"] == "read_tool_output":
                    # 豁免离线化（防 读回→离线→再读回 递归死循环，实测 56 步绕路事故）。
                    # 该工具自带 offset/limit 分页（单段上限 20k），正常分页不会被二次截断；
                    # 兜底只拦异常超长（超 cap 的恶意/异常请求），提示用分页续读而非丢失。
                    if len(text) > 25000:  # 单段上限 20k + 头部开销，兜底只拦异常超长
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
            state.scratchpad.setdefault("tools_used", []).append(result.name)
            # 收尾引用校验的进度来源：提取本工具输出中应被最终回答引用的关键内容
            # （数值/路径/URL，确定性正则，零 LLM）。收尾时若候选回答一个都没引用 → 拦截。
            for _tk in _extract_citable_tokens(text):
                state.scratchpad.setdefault("_tool_tokens", set()).add(_tk)
            # 计划完成度打勾：给「首个未完成且 expect_tools 含本工具」的步骤标记完成。
            # 这是根治"任务没做完就收尾"的进度来源——引擎按结构化契约记录，不依赖模型自述。
            _mark_plan_step(state, result.name)
            # 写承诺门：成功执行的写类工具记入 _write_tools_called（收尾前检查用）
            if _is_write_action(result.name, agent.sensitive):
                state.scratchpad.setdefault("_write_tools_called", []).append(result.name)
        else:
            # 传输层故障（子进程崩溃/超时/管道断）→ 记账，连续失败自动下线该工具组，
            # 防止模型反复调用失效工具拖垮会话
            if agent._is_transport_failure(result.error):
                if not state.scratchpad.get("_subgraph"):  # 子图并发：不污染主引擎工具组故障计数
                    spec = agent.registry.get(call["action"])
                    if spec and spec.source:
                        # per-thread 隔离：每个会话独立的故障计数
                        if state.thread_id not in agent._group_failures:
                            agent._group_failures[state.thread_id] = {}
                        agent._group_failures[state.thread_id][spec.source] = \
                            agent._group_failures[state.thread_id].get(spec.source, 0) + 1
            # 错误也回填，由 LLM 读取后自愈（无需专门的 fixer 节点）
            text = f"[工具 {result.name} 报错] {result.error}"
        # 异常序列检测：成功与失败调用都纳入——失败重试循环同样危险，必须检测
        agent._check_anomaly(state, result.name, ok=result.ok)
        # 探索收编计数：读/检索类成功调用达阈值 → 在下一轮 llm 注入"打包子代理"提示
        # （per-turn 计数，_explore_reads 已在 run 启动清理清单）
        if (result.ok and result.name in _EXPLORE_TOOLS
                and not state.scratchpad.get("_subgraph")
                and "parallel_delegate" in {s.name for s in agent.registry.list_tools()}):
            n = state.scratchpad.get("_explore_reads", 0) + 1
            state.scratchpad["_explore_reads"] = n
            if n in agent._explore_nudge_at:
                state.scratchpad["explore_nudge"] = (
                    f"你本轮已连续进行 {n} 次读取/检索类调用，中间结果正在膨胀主对话上下文。"
                    "请把**剩余的探索工作**整理成一句明确的调研任务，改用 parallel_delegate 工具"
                    "交给子代理执行——子代理有独立上下文，只在完成后把结论带回主对话；"
                    "收到结论后直接整合作答，不要再在主对话里逐个 grep/read。")
        # function calling 协议：role=tool 必须配 tool_call_id
        state.messages.append({
            "role": "tool",
            "tool_call_id": call.get("id"),
            "content": text,
        })
        # 中途落盘（崩溃容灾）：每 5 步持久化一次 SQLite——进程被杀最多丢最近 5 步，
        # 避免长轮任务（几十步工具调用）中途崩溃整轮丢失（此前只在 _finalize 落盘）
        if state.step_count and state.step_count % 5 == 0:
            try:
                await agent.saver.save(state.thread_id, state)
            except Exception:  # noqa: BLE001 - 落盘失败不阻塞执行（内存副本仍在）
                logger.debug("中途 SQLite 落盘失败（不影响主流程）", exc_info=True)
        return state

    async def route_tool(state: SynapseState) -> str:
        # U1/U3: 连续失败 / 异常循环 → 改走 planner 重规划（而非永远回 llm 自愈）
        # 子图（fan-out 并发单元）未注册 planner_node：禁用重规划分支，
        # 否则会路由到未注册节点触发 NodeNotFoundError，整段子任务报销（BUG 1 修复）
        if agent.enable_planning and not state.scratchpad.get("_subgraph"):
            # 已达重规划上限：不再强制重规划，退回 llm 由其收尾/向用户说明
            if state.scratchpad.get("_replan_count", 0) >= agent.max_replans:
                state.scratchpad.pop("_force_replan", None)
                state.scratchpad.pop("_replan_reason", None)
                return "llm_node"
            if state.scratchpad.get("_force_replan"):
                return "planner_node"
            streak = state.scratchpad.get("_tool_fail_streak", 0)
            if streak >= agent.router_fail_threshold:
                # 真读权重：注入历史 llm→tool 路径成功率，辅助 planner 换更优工具
                htxt = ""
                try:
                    from app import synapses
                    edges = {f"{e['from']}>{e['to']}": e for e in synapses.stats(limit=50)}
                    e = edges.get("llm_node>tool_node")
                    if e and e.get("ok_rate") is not None:
                        htxt = f"（历史 llm→tool 路径成功率 {e['ok_rate']:.0f}%）"
                except Exception:  # noqa: BLE001 - 权重读取失败不影响重规划
                    htxt = ""
                state.scratchpad["_force_replan"] = True
                state.scratchpad["_replan_reason"] = (
                    f"连续 {streak} 次工具调用失败（最后失败工具："
                    f"{state.scratchpad.get('_last_failed_tool','?')}），"
                    f"原策略不可行，请回到规划换一套不同思路与工具。{htxt}")
                return "planner_node"
        # U2: 成功工具产出 → 先过客观验证门（verify-then-commit），而非直接回 LLM
        if agent.enable_verification and state.scratchpad.get("last_tool_call", {}).get("ok"):
            return "verify_node"
        return "llm_node"  # 成功/未达阈值：交回 LLM 由其自愈或收尾

    async def verify_node(state: SynapseState) -> SynapseState:
        """客观验证门（U2 verify-then-commit）：对 tool 产出做确定性校验（JSON 合法性、

        执行失败标记、空结果等），不依赖 LLM 主观判断。失败则标记问题，由 route_verify
        让 LLM 修正后重试；通过则放行回 llm 决定下一步或收尾。"""
        call = state.scratchpad.get("last_tool_call") or {}
        if not call.get("ok"):
            return state  # 失败工具不验证（U1 已处理重规划/自愈）
        # 取最后一条工具消息内容
        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        text = tool_msgs[-1].get("content", "") if tool_msgs else ""
        issue = agent._objective_verify(call.get("name", ""), text)
        if issue:
            state.scratchpad["_verify_issue"] = issue
            state.scratchpad["_verify_attempts"] = state.scratchpad.get("_verify_attempts", 0) + 1
        else:
            state.scratchpad.pop("_verify_issue", None)
        return state

    async def route_verify(state: SynapseState) -> str:
        return _verify_circuit_break(agent, state)


    async def route_approval(state: SynapseState) -> str:
        return "tool_node" if state.error is None else "__END__"

    async def final_node(state: SynapseState) -> SynapseState:
        state.final_output = state.messages[-1].get("content", "")
        # 计划未完成（拦截配额用尽后放行）→ 如实追加提示，不静默假装全部完成。
        # 这是守门的兜底面：宁可让用户知道"这几步没做"，也不要模型说完成了就算完成。
        _inc = state.scratchpad.get("plan_incomplete")
        if _inc:
            state.final_output += (
                "\n\n---\n⚠️ 引擎提示：本次任务的执行计划中，"
                f"以下 {len(_inc)} 个步骤未被执行完成：\n"
                + "\n".join(f"- {g}" for g in _inc)
                + "\n（引擎已多次要求继续，模型仍未执行；请确认是否需要补充完成。）"
            )
        _budget_hit = state.scratchpad.get("_budget_hit")
        if _budget_hit:
            state.final_output += (
                "\n\n---\n⚠️ 任务已达 token 预算上限（SA_MAX_TASK_TOKENS），引擎在此终止。"
                "如需继续：调大该环境变量，或把任务拆小后重试。"
            )
        # 幻觉守门 v2 兜底面：无工具证据的具体断言（拦截配额用尽后放行）→ 如实标注
        # 「未经查证」，让用户自行判断采信度，绝不静默假装可信。
        if state.scratchpad.get("_unverified_answer"):
            state.final_output += (
                "\n\n---\n⚠️ 引擎提示：本回答包含具体数值/状态断言，但全程未调用工具核实"
                "（引擎已多次拦截无效）；具体信息请验证后再采信。"
            )
        return state

    # U4: fan-out 并行节点（图内 fan-in 汇聚）。消费 planner 标注的 parallel_groups，
    # 每组内子任务并发跑独立子图（各自独立 SynapseState，主 state 仅在汇聚阶段写一次，无竞态）。
    async def fan_node(state: SynapseState) -> SynapseState:
        import asyncio  # 并发子任务
        groups = state.scratchpad.pop("parallel_groups", None)
        if not groups:
            return state
        results: List[str] = []
        for group in groups:  # 组间顺序，组内并发
            tasks = [t for t in (group or []) if isinstance(t, str) and t.strip()]
            if not tasks:
                continue
            outs = await asyncio.gather(
                *(agent._parallel_subrun(state.thread_id, t, budget=max(6, agent.max_steps // 3))
                  for t in tasks),
                return_exceptions=True,
            )
            for t, out in zip(tasks, outs):
                if isinstance(out, Exception):
                    results.append(f"## 子任务（{t}）\n[执行异常] {type(out).__name__}: {out}")
                else:
                    results.append(f"## 子任务（{t}）\n{out}")
                    # 子任务在子图里跑，主图 tool_node 看不到 → 主计划要在汇聚时按
                    # 子任务文本打勾，否则收尾门会把已完成的步骤误报成未完成。
                    _mark_plan_by_text(state, f"{t}\n{out}")
        state.scratchpad["_parallel_results"] = results
        state.scratchpad["_node_detail"] = {
            "type": "fan", "groups": len(groups), "tasks": len(results),
        }
        return state

    async def route_fan(state: SynapseState) -> str:
        return "llm_node"  # 汇聚后回 llm 整合最终答复

    # U5: 图可配置化——拓扑（节点/边/router）由 graph_config.json 定义，handler 由代码/技能注册。
    agent.graph_spec = agent._load_graph_spec()
    _HANDLERS = {
        "planner_node": planner_node, "llm_node": llm_node,
        "tool_node": tool_node, "verify_node": verify_node,
        "reflect_node": reflect_node, "fan_node": fan_node,
        "final_node": final_node,
        "route_planner": route_planner, "route_llm": route_llm,
        "route_tool": route_tool, "route_verify": route_verify,
        "route_reflect": route_reflect, "route_fan": route_fan,
        "route_approval": route_approval,
    }
    _HANDLERS["approval_node"] = HumanApprovalNode(task="tool_approval")
    for n in agent.graph_spec["nodes"]:
        # 条件节点（如验证门）按引擎开关跳过
        if n.get("condition") == "verification" and not agent.enable_verification:
            continue
        h = _HANDLERS.get(n["handler"])
        if h is None:
            continue
        opts = {k: n[k] for k in ("max_retries", "compress") if k in n}
        app.add_node(n["id"], h, **opts)
        rk = n.get("router")
        if rk and rk in _HANDLERS:
            app.add_router(n["id"], _HANDLERS[rk])
    for e in agent.graph_spec.get("edges", []):
        app.add_edge(e["from"], e["to"])
    app.set_entry_point(
        agent.graph_spec.get("entry_default", "planner_node") if agent.enable_planning
        else agent.graph_spec.get("entry_no_plan", "llm_node"))
    # U4: 收集节点闭包引用，供 _parallel_subrun 构建并发子图时复用
    agent._node_fns = {
        k: _HANDLERS[k] for k in
        ("llm_node", "tool_node", "verify_node", "reflect_node", "final_node",
         "route_llm", "route_tool", "route_verify", "route_reflect")
        if k in _HANDLERS
    }
    agent.tracer.attach(app)
    agent.app = app


def _verify_circuit_break(agent, state: SynapseState) -> str:
    """验证门路由决策（可离线单测）：客观验证失败的重试计数与熔断。

    - 无问题 → llm_node（验证通过，继续）。
    - 有问题且未超 ``max_verifications`` → 注入警告回 llm_node 修正（verify-then-fix）。
    - 超过验证熔断阈值 → **不再回炉重试**，直接降级到 final_node 并附明确失败原因，
      避免验证恒败时烧满全局步数上限（与 MaxStepsExceeded 降级收尾同构）。
    """
    issue = state.scratchpad.get("_verify_issue")
    if not issue:
        return "llm_node"  # 验证通过：继续（回到 llm 决定下一步或收尾）
    attempts = state.scratchpad.get("_verify_attempts", 0)
    if attempts <= agent.max_verifications:
        # 未超上限：让 LLM 看到校验失败并修正（verify-then-fix）
        state.scratchpad.setdefault("verify_warnings", []).append(issue)
        return "llm_node"
    # 超过验证熔断阈值：降级收尾，明确告知失败原因（不烧满全局步数上限）
    reason = (
        f"⚠ 工具产出连续 {attempts} 次未通过客观验证（末次问题：{issue}），"
        f"已在验证熔断阈值内降级结束。建议：换用其它工具/参数，或人工确认后重试。"
    )
    state.scratchpad["_verify_exhausted"] = issue
    state.scratchpad["_truncated"] = True  # 任务级失败信号：验证熔断 = 未达预期
    state.messages.append({"role": "assistant", "content": reason})
    return "final_node"


# ---------------------------------------------------------------------------
# 收尾质量统一守门（2026-08-31 重构）：把原来串行的 5 道门（拒绝 / 事实无证据 /
# 计划未完 / 未引用工具结果 / 泄露工具输出）合并为单道门。
# 旧实现每道门各自独占 LLM 轮次（range(3) 常被门抢占 → 模型没轮次改内容，半修残稿）；
# 现一次跑全部检测、合并成一条 nudge 暴露所有问题、共享一个重试预算
# （_QUALITY_NUDGE_LIMIT），预算用尽对仍失败项打标放行（事实→_unverified_answer /
# 计划→plan_incomplete），绝不静默假装可信。
_QUALITY_NUDGE_LIMIT = 2

# 合法出路识别：回答中显式声明「推算/估算/非实时/凭记忆/训练数据/公开资料」等
# 具体来源或推算过程 → 视为已如实交代证据状态，放行。
# v2 早期曾含"常识/通用知识"，但实测模型只要吐"常识"二字即可零成本绕过事实门
# （如"常见常识""这是常识"），属可被随意利用的豁免 → 已移除。未交代任何推算/
# 来源过程的裸"常识"断言不再豁免，仍须走证据或显式声明推算依据。
_SOURCE_DECLARATION = re.compile(
    r"推算|估算|非实时|并非实时|不是实时|凭记忆|训练数据|公开资料",
    re.I,
)


def _plan_pending(state: SynapseState) -> List[Dict[str, Any]]:
    """返回计划中仍未完成的步骤（无 expect_tools 的步骤视为自动完成）。"""
    plan = state.scratchpad.get("plan")
    if not isinstance(plan, list):
        return []
    out = []
    for s in plan:
        if not isinstance(s, dict) or s.get("done"):
            continue
        if s.get("expect_tools"):  # 空 = 无需工具 → 不算待办
            out.append(s)
    return out


def _reconcile_plan(state: SynapseState) -> None:
    """收尾前用「实际调用过的工具」给计划对账（幂等，覆盖所有执行路径）。

    为什么需要：并行批次在 deepcopy 的副本上执行，只有 _LIST_KEYS 会累加回主
    state，**plan 的打勾会随副本被丢弃**（实测：5 个工具全跑完，收尾门仍报
    "4 步未完成"）。与其修并发合并，不如在判定前按事实对账一次——工具都是
    真的调过了，计划就该认账。顺序：① 精确对账（步骤 expect_tools ∩ 已用工具）
    ② 剩余用"已调用工具数"进度式放行（与 _mark_plan_step 同一取舍：宁放行不误拦）。
    """
    plan = state.scratchpad.get("plan")
    if not isinstance(plan, list) or not plan:
        return
    used = list(state.scratchpad.get("tools_used") or [])
    if not used:
        return
    pending = [s for s in plan
               if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
    if not pending:
        return
    used_set = set(used)
    for s in list(pending):
        if set(s.get("expect_tools") or []) & used_set:
            s["done"] = True
            pending.remove(s)
            print(f"[plan:{state.thread_id[-8:]}] ⇩ 对账完成步骤「{s.get('goal','')[:24]}」", flush=True)
    # 剩余待办：工具调用次数已覆盖 → 进度式放行（planner 的工具预测不可靠是常态）
    _extra = len(used) - (len(plan) - len(pending))
    while pending and _extra > 0:
        s = pending.pop(0)
        s["done"] = True
        _extra -= 1
        print(f"[plan:{state.thread_id[-8:]}] ⇩ 对账放行步骤「{s.get('goal','')[:24]}」（进度式）", flush=True)


def _untrusted_blocks(state: SynapseState) -> List[str]:
    """提取本会话 tool 消息里 <untrusted_data> 块（泄露检测用）。"""
    blocks = []
    for m in state.messages:
        if m.get("role") != "tool":
            continue
        c = str(m.get("content", ""))
        s, e = c.find("<untrusted_data>"), c.find("</untrusted_data>")
        if s != -1 and e > s:
            blocks.append(c[s + 16:e])
    return blocks


def _factual_evidence_issue(state: SynapseState, cleaned: str) -> bool:
    """事实型问题无证据的具体断言（纯检测，不含配额）。触发：本轮无工具 +
    查询类请求 + 具体断言 + 未声明来源（合法出路）。"""
    sp = state.scratchpad
    if sp.get("_subgraph") or _session_used_tools(state):
        return False
    if not _is_query_request(_last_user_text(state)):
        return False
    if not _asserts_specifics(cleaned):
        return False
    if _SOURCE_DECLARATION.search(cleaned):
        return False
    return True


def _refusal_issue(state: SynapseState, cleaned: str) -> bool:
    """短句拒绝且本轮未尝试工具 → 应予纠正（真实受限场景不拦）。"""
    if _session_used_tools(state):
        return False
    return bool(_is_refusal(cleaned))


def _plan_issue(state: SynapseState) -> List[Dict[str, Any]]:
    """收尾前对账后仍未完成的计划步骤（子图不拦）。"""
    if state.scratchpad.get("_subgraph"):
        return []
    _reconcile_plan(state)
    return _plan_pending(state)


def _citation_issue(state: SynapseState, cleaned: str) -> bool:
    """调用过工具且提取到关键内容，候选回答却完全未引用 → 查了不报等于没查。"""
    if state.scratchpad.get("_subgraph"):
        return False
    citable = state.scratchpad.get("_tool_tokens") or set()
    if not citable or not state.scratchpad.get("tools_used"):
        return False
    return not any(t in cleaned for t in citable)


def _untrusted_echo_issue(state: SynapseState, cleaned: str) -> bool:
    """回复开头原文复述工具输出（untrusted_data 泄露）。"""
    if state.scratchpad.get("_subgraph") or not _session_used_tools(state):
        return False
    return _is_untrusted_echo(cleaned, _untrusted_blocks(state))


def _answer_quality_gate(state: SynapseState, cleaned: str) -> Optional[dict]:
    """收尾质量统一守门（机制层）。五类问题合并检查、合并一条 nudge、共享一个重试
    预算（_QUALITY_NUDGE_LIMIT），不再各自独占 LLM 轮次。返回：
      None                                   → 通过（调用方设 done）；
      {"nudge": MSG, "issues": [...]}         → 注入 MSG 并 continue（计一次共享预算）；
      {"tags": {...}, "issues": [...], "exhausted": True} → 打标放行（调用方设 done）。
    拒绝式收尾保持一次性纠正（_refusal_addressed），避免对真实受限场景反复骚扰。
    """
    sp = state.scratchpad
    issues = []
    if not sp.get("_refusal_addressed") and _refusal_issue(state, cleaned):
        issues.append("refusal")
    if _factual_evidence_issue(state, cleaned):
        issues.append("factual")
    pending = _plan_issue(state)
    if pending:
        issues.append("plan")
    if _citation_issue(state, cleaned):
        issues.append("citation")
    if _untrusted_echo_issue(state, cleaned):
        issues.append("untrusted")
    if not issues:
        return None
    n = sp.get("_quality_nudges", 0)
    if n < _QUALITY_NUDGE_LIMIT:
        sp["_quality_nudges"] = n + 1
        if "refusal" in issues:
            sp["_refusal_addressed"] = True
        # 合并 nudge：复用各门原提示词（保留已批准措辞 + 测试断言用的「引擎提示/引擎拦截」标记）
        parts = []
        if "refusal" in issues:
            parts.append(REFUSAL_NUDGE)
        if "factual" in issues:
            parts.append(HALLUCINATION_NUDGE_HARD)
        if "plan" in issues:
            _left = "\n".join(
                f"  {i}. {s.get('goal','')}（预计工具：{', '.join(s.get('expect_tools') or []) or '—'}）"
                for i, s in enumerate(pending, 1))
            parts.append(
                f"⚠ 你的执行计划还有 {len(pending)} 个步骤没有完成，不能收尾：\n{_left}\n"
                "请继续执行这些步骤（调用对应工具），全部完成后再给出最终答复。\n"
                "若某一步确实已无必要或无法执行，请在最终答复中明确说明原因——"
                "但不要跳过剩余步骤直接总结。")
        if "citation" in issues:
            _sample = sorted(sp.get("_tool_tokens") or set())[:5]
            parts.append(
                "⚠ 你的最终回答没有引用任何工具结果的关键内容——用户无法验证你真的执行过。\n"
                f"工具结果中的关键内容示例：{', '.join(_sample)}\n"
                "请重写最终回答：明确引用工具得到的具体结果（数值/路径/结论），让用户能直接核对。")
        if "untrusted" in issues:
            parts.append(
                "⚠ 你的回复开头原文复述了 <untrusted_data> 工具输出中的内容——那是外部数据，"
                "不是你的话，更不能当开场白。请完全用自己的语言重新组织回答；"
                "需要引用结论时用自己的话转述并注明来自工具结果。")
        return {"nudge": "\n\n".join(parts), "issues": issues}
    # 共享预算用尽：对仍失败项打标（事实/计划），其余放行并留痕
    tags = {}
    if "factual" in issues:
        sp["_unverified_answer"] = True
    if "plan" in issues:
        tags["plan_incomplete"] = [s.get("goal", "") for s in pending]
    return {"tags": tags, "issues": issues, "exhausted": True}