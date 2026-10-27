# -*- coding: utf-8 -*-
"""技能 / 规则 / 插件 域 HTTP 路由（原生 FastAPI）。"""
from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_admin_ctx, ok


async def handle_skills_list(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/skills —— 技能库索引 + 使用统计。"""
    from app import skills_lib
    sk = skills_lib.list_skills()
    usage = skills_lib.skill_usage()
    for s in sk:
        s["usage"] = usage.get(s["name"], {})
    return ok({"skills": sk, "count": len(sk)})


async def handle_skill_detail(request: Request, name: str,
                              ctx=Depends(get_admin_ctx)):
    """GET /api/skills/<name> —— 技能详情（含 SKILL.md 全文）。"""
    from app import skills_lib
    s = skills_lib.get_skill(name)
    if s is None:
        return fail(404, f"未找到技能：{name}", "NOT_FOUND")
    return ok(s.summary() | {"body": s.body})


async def handle_skill_create(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/skills —— 新建技能（body 为完整 SKILL.md 含 frontmatter）。"""
    from app import skills_lib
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
    from app import skills_lib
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
    from app import skills_lib
    deleted = skills_lib.delete_skill(name)
    if deleted:
        return ok()
    return fail(404, "未找到技能", "NOT_FOUND")


async def handle_skill_import(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/skills/import —— 从 git 导入技能（trust=thirdparty）。"""
    from app import skills_lib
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


async def handle_plugins_list(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/plugins —— 已导入 Agent Plugins 清单。"""
    from app import plugin_lib
    return ok({"plugins": plugin_lib.list_plugins()})


async def handle_plugin_import(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins —— 从 git 导入 Agent Plugin。"""
    from app import plugin_lib
    body = await body_json(request)
    url = str(body.get("url") or "").strip()
    if not url:
        return fail(400, "url 不能为空（git 仓库地址）", "INVALID_PARAM")
    try:
        r = plugin_lib.import_plugin_from_git(url)
        hint = (f"插件 {r['plugin']}@{r['version']}：技能 {len(r['skills'])} 个"
                f"（thirdparty 加载前需审批）、stdio MCP {len(r['mcp_servers'])} 个"
                "（重启后挂载）")
        if r["skipped"]:
            hint += "；跳过：" + "、".join(r["skipped"])
        return ok({"plugin": r, "hint": hint})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"导入失败：{exc}", "INTERNAL_ERROR")


async def handle_plugin_delete(request: Request, ctx=Depends(get_admin_ctx)):
    """DELETE /api/plugins?name= —— 卸载插件（级联删技能与 MCP 声明）。"""
    from app import plugin_lib
    pname = request.query_params.get("name", "")
    if not pname:
        return fail(400, "缺少 name 参数", "INVALID_PARAM")
    deleted = plugin_lib.remove_plugin(pname)
    if deleted:
        return ok()
    return fail(404, "未找到该插件", "NOT_FOUND")


async def handle_plugin_manager_list(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/plugins/manager —— 新插件系统清单。"""
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        out = [{
            "name": getattr(p, "name", ""),
            "version": getattr(p, "version", ""),
            "enabled": getattr(p, "enabled", False),
            "loaded": getattr(p, "loaded", False),
            "description": getattr(p, "description", ""),
        } for p in mgr.list_plugins(include_disabled=True)]
        return ok({"plugins": out, "count": len(out)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_plugin_manager_enable(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins/manager/enable —— 启用插件。"""
    body = await body_json(request)
    name = body.get("name", "")
    if not name:
        return fail(400, "缺少 name 字段", "INVALID_PARAM")
    try:
        from app.plugins import get_plugin_manager
        ok_ = get_plugin_manager().enable(name)
        if ok_:
            return ok({"name": name})
        return fail(404, "未找到插件", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_plugin_manager_disable(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins/manager/disable —— 禁用插件。"""
    body = await body_json(request)
    name = body.get("name", "")
    if not name:
        return fail(400, "缺少 name 字段", "INVALID_PARAM")
    try:
        from app.plugins import get_plugin_manager
        ok_ = get_plugin_manager().disable(name)
        if ok_:
            return ok({"name": name})
        return fail(404, "未找到插件", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_plugin_manager_uninstall(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins/manager/uninstall —— 卸载插件。"""
    body = await body_json(request)
    name = body.get("name", "")
    if not name:
        return fail(400, "缺少 name 字段", "INVALID_PARAM")
    try:
        from app.plugins import get_plugin_manager
        ok_ = get_plugin_manager().uninstall(name)
        if ok_:
            return ok({"name": name})
        return fail(404, "未找到插件", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_plugin_manager_install(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins/manager/install —— 从 URL 或本地目录安装插件。"""
    body = await body_json(request)
    url, source_dir = body.get("url", ""), body.get("source_dir", "")
    if not url and not source_dir:
        return fail(400, "必须提供 url 或 source_dir", "INVALID_PARAM")
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        name = mgr.install_from_url(url) if url else mgr.install_from_dir(source_dir)
        if name is None:
            return fail(500, "插件安装失败", "PLUGIN_INSTALL_ERROR")
        return ok({"name": name, "installed": True,
                   "message": f"插件 {name} 安装成功"})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "PLUGIN_ERROR")


async def handle_plugin_manager_update(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/plugins/manager/update —— 更新已有插件。"""
    body = await body_json(request)
    name = body.get("name", "")
    url, source_dir = body.get("url", ""), body.get("source_dir", "")
    if not name:
        return fail(400, "缺少 name 字段", "INVALID_PARAM")
    if not url and not source_dir:
        return fail(400, "必须提供 url 或 source_dir", "INVALID_PARAM")
    try:
        from app.plugins import get_plugin_manager
        ok_ = get_plugin_manager().update_plugin(
            name, source_dir=source_dir or None, url=url or None)
        if not ok_:
            return fail(500, "插件更新失败", "PLUGIN_UPDATE_ERROR")
        return ok({"name": name, "updated": True,
                   "message": f"插件 {name} 更新成功"})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "PLUGIN_ERROR")
