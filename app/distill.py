"""技能自蒸馏（Skill Self-Distillation）—— "轨迹即技能"。

复杂任务成功后，把本次执行轨迹蒸馏为可复用 SKILL.md（步骤/关键参数/坑），
写入 .skills/ —— 每成功一次任务 = 系统长出一项能力（自进化闭环）。

与「轨迹即经验」（_absorb_experience，1-2 句进记忆）并存：
- 经验记忆：快、浅，供规划器参考；
- 技能蒸馏：重、结构化，供 find_skill/load_skill 直接复用。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app import skills_lib

# 蒸馏判定：步骤数（含工具调用）≥4 且至少 2 个工具，才有可复用路径
MIN_STEPS = 4
MIN_TOOLS = 2

DISTILL_PROMPT = (
    "你是技能蒸馏器。根据一次成功任务的执行轨迹，把「怎么完成这类任务」蒸馏成一份 SKILL.md 技能。\n"
    "要求：\n"
    "- 技能必须**可执行**：步骤要具体到工具名和关键参数（如『用 list_directory 列出目录，用 move_file 移动文件』），\n"
    "  不要抽象原则；包含任务中确认的**具体信息**（路径、表名、URL、关键数值）作为示例。\n"
    "- 包含『关键坑』小节：执行中遇到过的失败、绕过的坑、需要注意的边界。\n"
    "- frontmatter 格式：\n"
    "  ---\n"
    "  name: <小写连字符技能名，如 download-organizer>\n"
    "  description: <一句话描述何时用此技能，含触发场景，30 字内>\n"
    "  ---\n"
    "  正文用 Markdown，中文，结构清晰（## 步骤 / ## 关键坑）。\n"
    "只输出 SKILL.md 全文，不要多余说明。"
)


def should_distill(step_count: int, tools_used: List[str], ok: bool) -> bool:
    """蒸馏判定：任务成功 + 步骤/工具足够（有可复用路径）。"""
    if not ok:
        return False
    if step_count < MIN_STEPS:
        return False
    return len(set(tools_used or [])) >= MIN_TOOLS


def _parse_skill(body: str) -> Optional[Dict[str, str]]:
    """从 LLM 输出提取 SKILL.md；校验 frontmatter name/description 合法性。"""
    m = re.search(r"^---\s*\n(.*?)\n---\s*\n(.*)$", body, re.S | re.M)
    if not m:
        return None
    fm, content = m.group(1), m.group(2)
    name = re.search(r"^name:\s*([\w-]+)", fm, re.M)
    desc = re.search(r"^description:\s*(.+)$", fm, re.M)
    if not name or not desc:
        return None
    return {"name": name.group(1).strip().lower()[:64],
            "description": desc.group(1).strip()[:80],
            "body": body.strip()}


async def distill_skill(state: Any, router: Any, model: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """蒸馏入口：轨迹 → LLM 生成 SKILL.md → 写入 .skills/（同名存在则跳过）。

    model：蒸馏所用模型（调用方传 active model）；None 时交给 router 默认。
    失败/重复静默跳过，不影响主流程（后台执行）。
    """
    tools_used = state.scratchpad.get("tools_used") or []
    if not should_distill(state.step_count, tools_used, bool(state.final_output)):
        return None
    req = next((m.get("content", "") for m in reversed(state.messages)
                if m.get("role") == "user"), "")
    tool_seq = " → ".join(tools_used[:10]) or "无工具"
    try:
        r = await router.chat(
            [{"role": "system", "content": DISTILL_PROMPT},
             {"role": "user", "content": (
                 f"用户请求：{req}\n"
                 f"执行轨迹：{tool_seq}（共 {state.step_count} 步，工具 {len(set(tools_used))} 种）\n"
                 f"最终结果：{(state.final_output or '')[:300]}\n"
                 f"反思修订：{state.scratchpad.get('reflection_count', 0)} 轮"
             )}],
            model=model,
        )
    except Exception:  # noqa: BLE001
        return None
    parsed = _parse_skill(r.content or "")
    if not parsed:
        return None
    # 同名技能已存在 → 跳过（避免重复蒸馏堆积）；description 冲突时更新描述即可
    existing = skills_lib.get_skill(parsed["name"])
    if existing is not None:
        return None
    try:
        # 蒸馏产物打 source=distill 标记：供生命周期淘汰（只淘汰自动生成，不碰用户导入）
        body = skills_lib._inject_trust(parsed["body"], trust="local", source="distill")
        s = skills_lib.create_skill(parsed["name"], body)
        # 建立使用记录基线（created=now）：30 天无命中才进入闲置淘汰，防刚蒸馏即被删
        try:
            skills_lib.note_skill_used(parsed["name"])
        except Exception:  # noqa: BLE001
            pass
        # 蒸馏后触发淘汰：超上限/闲置的旧蒸馏技能自动清理（防技能库无限膨胀）
        try:
            skills_lib.prune_distilled()
        except Exception:  # noqa: BLE001
            pass
        return s
    except ValueError:
        return None
