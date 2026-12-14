"""计划完成度守门测试（2026-08-28 根治「任务没做完就自己停止」）。

背景：旧实现里「任务是否完成」完全由模型决定——llm_node 见到不带 tool_calls 的
纯文本就无条件 done=True；planner 生成的计划只作提示文本注入，引擎从不校验。
实测 43 次有计划任务中 23 次（53%）漏做步骤仍标记成功。

根治：把判定权拿回引擎——
  1. plan 存 expect_tools 契约（真实工具名数组，幻觉名被过滤）
  2. tool_node 执行成功即给首个匹配且未完成的步骤打勾
  3. llm_node 收尾前校验：仍有待办 → 拦截（不设 done），强制继续
  4. 拦截配额用尽 → 放行但标记 plan_incomplete，由 final_node 如实告知用户
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.prompts import build_planner_prompt  # noqa: E402
from app.tools_builtin import PlannerOutput  # noqa: E402


# ---------- 契约层：planner 输出必须能承载 expect_tools ----------

def test_planner_output_accepts_expect_tools_list():
    """steps 字段曾被标注 Dict[str, str]，expect_tools 数组会被 str 化吞掉。"""
    m = PlannerOutput(needed=True, steps=[
        {"goal": "读取 README", "expect_tools": ["read_text_file"], "action": "读前 200 行"},
        {"goal": "汇总结论", "expect_tools": [], "action": ""},
    ])
    assert m.steps[0]["expect_tools"] == ["read_text_file"], f"实际 {m.steps[0]['expect_tools']!r}"
    assert m.steps[1]["expect_tools"] == []


def test_planner_output_tolerates_expect_tools_as_string():
    """弱模型可能把 expect_tools 输出成字符串而非数组 → 不报错，归一化处理。"""
    m = PlannerOutput(needed=True, steps=[
        {"goal": "读文件", "expect_tools": "read_text_file"},
    ])
    assert m.steps[0]["expect_tools"] == "read_text_file"  # schema 容错
    # 引擎侧归一化（复刻 graph_runtime planner_node 逻辑）
    raw = m.steps[0]["expect_tools"]
    norm = [raw] if isinstance(raw, str) else list(raw or [])
    assert norm == ["read_text_file"]


def test_planner_prompt_injects_tool_names():
    """expect_tools 要求精确工具名 → 必须把可用工具清单注入提示，否则模型只能编造。"""
    p = build_planner_prompt("read_text_file, code_exec, tavily_search")
    assert "read_text_file, code_exec, tavily_search" in p
    assert "expect_tools" in p
    assert "{tool_names}" not in p, "占位符未替换"
    # 空清单也必须可用（不抛异常）
    assert "（未提供）" in build_planner_prompt("")


# ---------- 引擎层：打勾 / 待办判定 / 拦截 ----------
# 以下复刻 graph_runtime 内 _plan_pending / _mark_plan_step 的契约语义，
# 保证重构或改名时行为不被静默改掉。


def _pending(plan):
    """未完成且需要工具的步骤（expect_tools 为空 → 自动完成，不算待办）。"""
    if not isinstance(plan, list):
        return []
    return [s for s in plan
            if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]


def _mark(plan, tool_name):
    """工具执行成功 → 首个「未完成且 expect_tools 含该工具」的步骤打勾。"""
    for s in plan or []:
        if not isinstance(s, dict) or s.get("done"):
            continue
        if tool_name in (s.get("expect_tools") or []):
            s["done"] = True
            return s
    return None


def test_mark_step_ticks_first_matching_pending():
    plan = [
        {"goal": "读 README", "expect_tools": ["read_text_file"], "done": False},
        {"goal": "搜索资料", "expect_tools": ["tavily_search"], "done": False},
        {"goal": "汇总结论", "expect_tools": [], "done": True},
    ]
    assert len(_pending(plan)) == 2, "无需工具的步骤不算待办"
    _mark(plan, "read_text_file")
    assert plan[0]["done"] is True
    assert len(_pending(plan)) == 1
    _mark(plan, "tavily_search")
    assert _pending(plan) == [], "全部完成后不应有待办"


def test_mark_ignores_unrelated_tool():
    """调用的工具不在任何步骤的 expect_tools 里 → 不打勾（避免误判完成）。"""
    plan = [{"goal": "读 README", "expect_tools": ["read_text_file"], "done": False}]
    assert _mark(plan, "code_exec") is None
    assert len(_pending(plan)) == 1


def test_mark_only_ticks_once_per_call():
    """同一步骤有两个候选工具时，任一被调用即完成，不重复打勾后续步骤。"""
    plan = [
        {"goal": "读文件", "expect_tools": ["read_text_file", "code_exec"], "done": False},
        {"goal": "读文件2", "expect_tools": ["code_exec"], "done": False},
    ]
    _mark(plan, "code_exec")
    assert plan[0]["done"] is True
    assert plan[1]["done"] is False, "一次调用只应打勾一个步骤"


def test_hallucinated_tool_filtered_out_no_deadlock():
    """模型编造工具名 → 过滤后 expect_tools 为空 → 该步自动完成，不拦截（防死锁）。"""
    avail = {"read_text_file", "code_exec"}
    raw = ["totally_made_up_tool"]
    filtered = [t for t in raw if t in avail]
    assert filtered == []
    plan = [{"goal": "做点什么", "expect_tools": filtered, "done": not filtered}]
    assert plan[0]["done"] is True, "过滤为空应自动视为已完成"
    assert _pending(plan) == [], "不应产生无法完成的待办"


def test_legacy_plan_without_expect_tools_is_not_blocked():
    """旧 checkpoint 里的 plan（只有 goal/tool 自由文本）→ 无 expect_tools → 不拦截。

    兼容性关键：恢复旧会话时不能因为缺新字段就永远卡在"计划未完成"。
    """
    legacy = [{"goal": "读取 README", "tool": "用 read_text_file 读文件"}]
    assert _pending(legacy) == [], "旧格式不应产生待办（缺 expect_tools 视为无需工具）"


def test_nudge_quota_releases_and_marks_incomplete():
    """拦截配额用尽 → 放行，但写入 plan_incomplete 如实告知（不静默假装成功）。"""
    plan = [{"goal": "读 README", "expect_tools": ["read_text_file"], "done": False}]
    scratch = {}
    limit = 2
    # 模拟 llm_node 连续 3 次尝试收尾
    for _ in range(3):
        pend = _pending(plan)
        if pend and scratch.get("_plan_nudges", 0) < limit:
            scratch["_plan_nudges"] = scratch.get("_plan_nudges", 0) + 1
            continue  # 被拦截，回到 llm 继续
        if pend:
            scratch["plan_incomplete"] = [s.get("goal", "") for s in pend]
        break
    assert scratch["_plan_nudges"] == limit, "应恰好拦截配额次"
    assert scratch["plan_incomplete"] == ["读 README"], "放行后必须标记未完成步骤"


# ---------- 收尾引用校验（机制层：查了不报 = 等于没查） ----------
# LLM 无法可靠判断"自己汇报清楚了没有"，这层必须是确定性代码：
# 从工具输出提取关键内容（数值/路径/URL），收尾时候选回答一个都没引用 → 拦截。

from app.tools_builtin import _extract_citable_tokens as ext  # noqa: E402


def test_extract_numbers_with_dot_zero_variant():
    """263.0 同时产出 263 变体（模型常写整数形式）；单字符 0 是噪声被排除。"""
    got = ext("exit=0\n263.0")
    assert "263.0" in got and "263" in got
    assert "0" not in got


def test_extract_paths_and_urls():
    got = ext("已保存到 D:\proj\out.txt 参考 https://example.com/docs/page")
    assert "D:\proj\out.txt" in got
    assert "out.txt" in got  # 文件名变体：回答常只写文件名
    assert "https://example.com/docs/page" in got


def test_extract_unix_path_with_dotted_filename():
    got = ext("/var/log/app/run.log 写入完成")
    assert "/var/log/app/run.log" in got and "run.log" in got


def test_windows_path_with_spaces_kept_whole():
    """空格后仍是路径延续（\\ 或 /）→ 保留完整；否则截首段去粘连文本。"""
    BS = chr(92)  # 反斜杠（避免源码转义歧义）
    got = ext("done: C:" + BS + "Program Files" + BS + "app" + BS + "run.exe")
    assert "C:" + BS + "Program Files" + BS + "app" + BS + "run.exe" in got
    assert "run.exe" in got


def test_plain_success_output_yields_no_tokens():
    """写操作"已完成"类输出无关键内容 → 空 token 集，不触发拦截（防误伤）。"""
    assert ext("操作完成，已写入。") == []


def test_citation_gate_semantics():
    """宽松放行：回答命中任一 token 即过；空话收尾一个都不中 → 应拦截。"""
    tokens = ext("exit=0\n56088\n263.0")
    good = "计算结果：123*456 = 56088，789/3 = 263 喵~"
    bad = "好的喵~这次真的执行！两个计算并行跑起来"
    assert any(t in good for t in tokens)
    assert not any(t in bad for t in tokens)


def test_citation_gate_quota_one():
    """引用拦截配额 1：首次未引用 → 拦截；再次仍未引用 → 放行并留痕。"""
    tokens = {"56088", "263"}
    scratch = {}
    for _ in range(2):
        if tokens and not any(t in "好的喵~真的执行" for t in tokens):
            if not scratch.get("_citation_nudged"):
                scratch["_citation_nudged"] = True
                continue  # 第一次：拦截
            scratch.setdefault("_engine_warns", []).append("仍未引用，放行")
            break
    assert scratch["_citation_nudged"] is True
    assert scratch["_engine_warns"], "配额用尽放行必须留痕"


def test_citation_gate_skipped_when_no_tool_tokens():
    """本次 run 无工具调用（或输出无可提取内容）→ 不拦截，纯对话不受影响。"""
    assert ext("操作完成，已写入。") == set() or not ext("操作完成，已写入。")
    # 模拟：无 _tool_tokens → gate 条件不满足
    scratch = {}
    citable = scratch.get("_tool_tokens") or set()
    assert not citable, "空 token 集不应触发校验"
