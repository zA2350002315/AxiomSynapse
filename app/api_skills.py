"""技能 / 规则 / 插件 域 HTTP 路由处理器（从 server.py 外置）。

handler 签名：``def handle_xxx(h)`` / ``def handle_xxx(h, body)`` / ``def handle_xxx(h, body, name)``
/ ``def handle_xxx(h, name)``；``h`` 为 server.Handler 实例，共享状态经 ``h.svc`` 访问。
"""
from urllib.parse import urlparse, parse_qs


def handle_skills_list(h):
    """GET /api/skills —— 技能库索引（L0：name/description/trust，不给 body）+ 使用统计。"""
    from app import skills_lib
    sk = skills_lib.list_skills()
    usage = skills_lib.skill_usage()
    for s in sk:
        s["usage"] = usage.get(s["name"], {})
    h._success({"skills": sk, "count": len(sk)})
def handle_skill_detail(h, name):
    """GET /api/skills/<name> —— 技能详情（L1：含 SKILL.md 全文）。"""
    from app import skills_lib
    s = skills_lib.get_skill(name)
    if s is None:
        h._error(404, f"未找到技能：{name}", "NOT_FOUND")
        return
    h._success(s.summary() | {"body": s.body})
def handle_skill_create(h, body):
    """POST /api/skills —— 新建技能（body 为完整 SKILL.md 含 frontmatter）。"""
    from app import skills_lib
    name = str(body.get("name") or "").strip()
    skill_body = str(body.get("body") or "")
    if not name or not skill_body.strip():
        h._error(400, "name 与 body 不能为空", "INVALID_PARAM")
        return
    try:
        s = skills_lib.create_skill(name, skill_body)
        h._success({"ok": True, "skill": s})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")


def handle_skill_update(h, body, name):
    """POST /api/skills/<name> —— 覆盖技能 SKILL.md 全文。"""
    from app import skills_lib
    skill_body = str(body.get("body") or "")
    if not skill_body.strip():
        h._error(400, "body 不能为空", "INVALID_PARAM")
        return
    try:
        s = skills_lib.update_skill(name, skill_body)
        h._success({"ok": True, "skill": s})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")


def handle_skill_delete(h, name):
    """DELETE /api/skills/<name> —— 删除技能。"""
    from app import skills_lib
    ok = skills_lib.delete_skill(name)
    h._json(200 if ok else 404, {"ok": ok, "error": None if ok else "未找到技能"})


def handle_skill_import(h, body):
    """POST /api/skills/import —— 从 git/skills.sh 导入技能（trust=thirdparty）。"""
    from app import skills_lib
    url = str(body.get("url") or "").strip()
    name = str(body.get("name") or "").strip() or None
    if not url:
        h._error(400, "url 不能为空（git 仓库地址）", "INVALID_PARAM")
        return
    try:
        imported = skills_lib.import_skill_from_git(url, name=name)
        h._success({"ok": True, "imported": imported,
                     "hint": "已标记 trust=thirdparty：加载前需人工确认（前端可编辑 frontmatter 改为 local 手动信任）"})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"导入失败：{exc}", "INTERNAL_ERROR")


def handle_plugins_list(h):
    """GET /api/plugins —— Agent Plugins 1.0 已导入插件清单。"""
    from app import plugin_lib
    h._success({"plugins": plugin_lib.list_plugins()})
def handle_plugin_import(h, body):
    """POST /api/plugins —— 从 git 导入 Agent Plugin（技能 + stdio MCP）。"""
    from app import plugin_lib
    url = str(body.get("url") or "").strip()
    if not url:
        h._error(400, "url 不能为空（git 仓库地址）", "INVALID_PARAM")
        return
    try:
        r = plugin_lib.import_plugin_from_git(url)
        hint = (f"插件 {r['plugin']}@{r['version']}：技能 {len(r['skills'])} 个"
                f"（thirdparty 加载前需审批）、stdio MCP {len(r['mcp_servers'])} 个（重启后挂载）")
        if r["skipped"]:
            hint += "；跳过：" + "、".join(r["skipped"])
        h._success({"ok": True, "plugin": r, "hint": hint})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"导入失败：{exc}", "INTERNAL_ERROR")


def handle_plugin_delete(h):
    """DELETE /api/plugins?name= —— 卸载插件（级联删技能与 MCP 声明）。"""
    qs = parse_qs(urlparse(h.path).query)
    from app import plugin_lib
    pname = (qs.get("name") or [""])[0]
    if not pname:
        h._error(400, "缺少 name 参数", "INVALID_PARAM")
        return
    ok = plugin_lib.remove_plugin(pname)
    h._json(200 if ok else 404, {"ok": ok, "error": None if ok else "未找到该插件"})


# ============================================================================
# 新插件系统（PluginManager）管理接口
# ============================================================================

def handle_plugin_manager_list(h):
    """GET /api/plugins/manager —— 列出新插件系统中的所有插件。"""
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        plugins = mgr.list_plugins(include_disabled=True)
        result = []
        for p in plugins:
            result.append({
                "name": getattr(p, "name", ""),
                "version": getattr(p, "version", ""),
                "enabled": getattr(p, "enabled", False),
                "loaded": getattr(p, "loaded", False),
                "description": getattr(p, "description", ""),
            })
        h._success({"plugins": result, "count": len(result)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_plugin_manager_enable(h, body):
    """POST /api/plugins/manager/enable —— 启用插件。"""
    name = body.get("name", "")
    if not name:
        h._error(400, "缺少 name 字段", "INVALID_PARAM")
        return
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        ok = mgr.enable(name)
        h._json(200 if ok else 404, {"ok": ok, "name": name})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_plugin_manager_disable(h, body):
    """POST /api/plugins/manager/disable —— 禁用插件。"""
    name = body.get("name", "")
    if not name:
        h._error(400, "缺少 name 字段", "INVALID_PARAM")
        return
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        ok = mgr.disable(name)
        h._json(200 if ok else 404, {"ok": ok, "name": name})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_plugin_manager_uninstall(h, body):
    """POST /api/plugins/manager/uninstall —— 卸载插件。"""
    name = body.get("name", "")
    if not name:
        h._error(400, "缺少 name 字段", "INVALID_PARAM")
        return
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        ok = mgr.uninstall(name)
        h._json(200 if ok else 404, {"ok": ok, "name": name})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")



# ============================================================================
# 插件安装/更新接口
# ============================================================================

def handle_plugin_manager_install(h, body):
    """POST /api/plugins/manager/install —— 从 URL 或本地目录安装插件。

    参数：
    - url: 插件 zip 包 URL（与 source_dir 二选一）
    - source_dir: 本地插件目录（与 url 二选一）
    """
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        url = body.get("url", "")
        source_dir = body.get("source_dir", "")

        if not url and not source_dir:
            h._error(400, "必须提供 url 或 source_dir", "INVALID_PARAM")
            return

        if url:
            plugin_name = mgr.install_from_url(url)
        else:
            plugin_name = mgr.install_from_dir(source_dir)

        if plugin_name is None:
            h._error(500, "插件安装失败", "PLUGIN_INSTALL_ERROR")
            return

        h._success({
            "name": plugin_name,
            "installed": True,
            "message": f"插件 {plugin_name} 安装成功",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "PLUGIN_ERROR")


def handle_plugin_manager_update(h, body):
    """POST /api/plugins/manager/update —— 更新已有插件。

    参数：
    - name: 插件名称（必需）
    - url: 新插件 zip 包 URL（与 source_dir 二选一）
    - source_dir: 新插件本地目录（与 url 二选一）
    """
    try:
        from app.plugins import get_plugin_manager
        mgr = get_plugin_manager()
        name = body.get("name", "")
        url = body.get("url", "")
        source_dir = body.get("source_dir", "")

        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        if not url and not source_dir:
            h._error(400, "必须提供 url 或 source_dir", "INVALID_PARAM")
            return

        success = mgr.update_plugin(name, source_dir=source_dir or None, url=url or None)
        if not success:
            h._error(500, "插件更新失败", "PLUGIN_UPDATE_ERROR")
            return

        h._success({
            "name": name,
            "updated": True,
            "message": f"插件 {name} 更新成功",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "PLUGIN_ERROR")
