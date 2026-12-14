# -*- coding: utf-8 -*-
"""技能 / 规则 / 插件 域 HTTP 路由（原生 FastAPI）。"""
from fastapi import Depends, Request

from app.infra.http_utils import body_json, fail, get_admin_ctx, ok


async def handle_skills_list(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/skills —— 技能库索引 + 使用统计。"""
    from app.services import skills_lib
    sk = skills_lib.list_skills()
    usage = skills_lib.skill_usage()
    for s in sk:
        s["usage"] = usage.get(s["name"], {})
    return ok({"skills": sk, "count": len(sk)})


async def handle_skill_detail(request: Request, name: str,
                              ctx=Depends(get_admin_ctx)):
    """GET /api/skills/<name> —— 技能详情（含 SKILL.md 全文）。"""
    from app.services import skills_lib
    s = skills_lib.get_skill(name)
    if s is None:
        return fail(404, f"未找到技能：{name}", "NOT_FOUND")
    return ok(s.summary() | {"body": s.body})


async def handle_skill_create(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/skills —— 新建技能（body 为完整 SKILL.md 含 frontmatter）。"""
    from app.services import skills_lib
    body = await body_json(request)
    name = str(body.get("name") or "").strip()
    skill_body = str(body.get("body") or "")
    if not name or not skill_body.strip():
        return fail(400, "name 与 body 不能为空", "INVALID_PARAM")
    try:
        return ok({"skill": skills_lib.create_skill(name, skill_body)})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")


async def handle_skill_update(request: Request, name: str,
                              ctx=Depends(get_admin_ctx)):
    """POST /api/skills/<name> —— 覆盖技能 SKILL.md 全文。"""
    from app.services import skills_lib
    body = await body_json(request)
    skill_body = str(body.get("body") or "")
    if not skill_body.strip():
        return fail(400, "body 不能为空", "INVALID_PARAM")
    try:
        return ok({"skill": skills_lib.update_skill(name, skill_body)})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")


async def handle_skill_delete(request: Request, name: str,
                              ctx=Depends(get_admin_ctx)):
    """DELETE /api/skills/<name> —— 删除技能。"""
    from app.services import skills_lib
    deleted = skills_lib.delete_skill(name)
    if deleted:
        return ok()
    return fail(404, "未找到技能", "NOT_FOUND")


async def handle_skill_import(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/skills/import —— 从 git 导入技能（trust=thirdparty）。"""
    from app.services import skills_lib
    body = await body_json(request)
    url = str(body.get("url") or "").strip()
    if not url:
        return fail(400, "url 不能为空（git 仓库地址）", "INVALID_PARAM")
    try:
        imported = skills_lib.import_skill_from_git(
            url, name=(str(body.get("name") or "").strip() or None))
        return ok({
            "imported": imported,
            "hint": "已标记 trust=thirdparty：加载前需人工确认（可改 frontmatter 为 local 手动信任）",
        })
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"导入失败：{exc}", "INTERNAL_ERROR")
