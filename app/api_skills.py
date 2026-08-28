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
    h._json(200, {"skills": sk, "count": len(sk)})


def handle_skill_detail(h, name):
    """GET /api/skills/<name> —— 技能详情（L1：含 SKILL.md 全文）。"""
    from app import skills_lib
    s = skills_lib.get_skill(name)
    if s is None:
        h._json(404, {"error": f"未找到技能：{name}"})
        return
    h._json(200, s.summary() | {"body": s.body})


def handle_skill_create(h, body):
    """POST /api/skills —— 新建技能（body 为完整 SKILL.md 含 frontmatter）。"""
    from app import skills_lib
    name = str(body.get("name") or "").strip()
    skill_body = str(body.get("body") or "")
    if not name or not skill_body.strip():
        h._json(400, {"error": "name 与 body 不能为空"})
        return
    try:
        s = skills_lib.create_skill(name, skill_body)
        h._json(200, {"ok": True, "skill": s})
    except ValueError as exc:
        h._json(400, {"error": str(exc)})


def handle_skill_update(h, body, name):
    """POST /api/skills/<name> —— 覆盖技能 SKILL.md 全文。"""
    from app import skills_lib
    skill_body = str(body.get("body") or "")
    if not skill_body.strip():
        h._json(400, {"error": "body 不能为空"})
        return
    try:
        s = skills_lib.update_skill(name, skill_body)
        h._json(200, {"ok": True, "skill": s})
    except ValueError as exc:
        h._json(400, {"error": str(exc)})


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
        h._json(400, {"error": "url 不能为空（git 仓库地址）"})
        return
    try:
        imported = skills_lib.import_skill_from_git(url, name=name)
        h._json(200, {"ok": True, "imported": imported,
                     "hint": "已标记 trust=thirdparty：加载前需人工确认（前端可编辑 frontmatter 改为 local 手动信任）"})
    except ValueError as exc:
        h._json(400, {"error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        h._json(500, {"error": f"导入失败：{exc}"})


def handle_rules(h):
    """GET /api/rules —— 自我改进规则（引擎从失败中学习生成，注入 system）。"""
    from app import rules
    h._json(200, {"rules": rules.all_rules(), "count": len(rules.all_rules())})


def handle_rules_delete(h):
    """DELETE /api/rules?error_type= —— 删除规则（用户认为过时/错误时手动移除）。"""
    qs = parse_qs(urlparse(h.path).query)
    et = (qs.get("error_type") or [""])[0]
    if not et:
        h._json(400, {"error": "缺少 error_type 参数"})
        return
    from app import rules
    ok = rules.remove(et)
    h._json(200, {"ok": ok, "rules": rules.all_rules(), "count": len(rules.all_rules())})


def handle_plugins_list(h):
    """GET /api/plugins —— Agent Plugins 1.0 已导入插件清单。"""
    from app import plugin_lib
    h._json(200, {"plugins": plugin_lib.list_plugins()})


def handle_plugin_import(h, body):
    """POST /api/plugins —— 从 git 导入 Agent Plugin（技能 + stdio MCP）。"""
    from app import plugin_lib
    url = str(body.get("url") or "").strip()
    if not url:
        h._json(400, {"error": "url 不能为空（git 仓库地址）"})
        return
    try:
        r = plugin_lib.import_plugin_from_git(url)
        hint = (f"插件 {r['plugin']}@{r['version']}：技能 {len(r['skills'])} 个"
                f"（thirdparty 加载前需审批）、stdio MCP {len(r['mcp_servers'])} 个（重启后挂载）")
        if r["skipped"]:
            hint += "；跳过：" + "、".join(r["skipped"])
        h._json(200, {"ok": True, "plugin": r, "hint": hint})
    except ValueError as exc:
        h._json(400, {"error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        h._json(500, {"error": f"导入失败：{exc}"})


def handle_plugin_delete(h):
    """DELETE /api/plugins?name= —— 卸载插件（级联删技能与 MCP 声明）。"""
    qs = parse_qs(urlparse(h.path).query)
    from app import plugin_lib
    pname = (qs.get("name") or [""])[0]
    if not pname:
        h._json(400, {"error": "缺少 name 参数"})
        return
    ok = plugin_lib.remove_plugin(pname)
    h._json(200 if ok else 404, {"ok": ok, "error": None if ok else "未找到该插件"})
