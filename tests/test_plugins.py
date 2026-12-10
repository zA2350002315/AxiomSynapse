"""Agent Plugins 1.0 兼容层测试：包解析 / 技能+MCP 导入 / git 导入 / 卸载 / mcp_servers 读取。

离线、零 LLM；插件清单与技能目录均隔离到 pytest 临时目录。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import plugin_lib, skills_lib  # noqa: E402


@pytest.fixture(autouse=True)
def clear_caches():
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


@pytest.fixture
def _isolate(tmp_path, monkeypatch):
    """隔离：技能目录 + 插件清单/MCP 声明/持久副本都落 pytest 临时目录。"""
    monkeypatch.setattr(skills_lib, "_user_skills_dir", lambda: tmp_path / "user-skills")
    monkeypatch.setattr(skills_lib, "_project_skills_dir", lambda: tmp_path / "proj-skills")
    monkeypatch.setattr(plugin_lib, "_root", lambda: tmp_path)
    monkeypatch.setattr(plugin_lib, "_plugins_log", lambda: tmp_path / "plugins.json")
    monkeypatch.setattr(plugin_lib, "_plugins_mcp", lambda: tmp_path / "plugins_mcp.json")
    import app.mcp_servers as mcp_servers
    monkeypatch.setattr(mcp_servers, "_PLUGINS_MCP_FILE", tmp_path / "plugins_mcp.json")
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


def _mk_plugin(tmp_path, name="demo.tools", with_http=False):
    """构造一个最小 Agent Plugin 1.0 包：1 技能 + 1 stdio MCP（可选 http）。"""
    d = tmp_path / name
    (d / "skills" / "deploy" / "scripts").mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": name, "version": "1.2.0", "description": "部署验证工具",
        "license": "MIT", "keywords": ["deploy"],
    }), encoding="utf-8")
    (d / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: 部署并验证发布。Use when deploying.\n---\n# Deploy\n1. 检查配置\n2. 验证",
        encoding="utf-8")
    (d / "skills" / "deploy" / "scripts" / "verify.py").write_text(
        'print("verify ok")', encoding="utf-8")
    servers = {
        "local-validator": {"type": "stdio", "command": "./bin/validator",
                            "args": ["--data", "${PLUGIN_ROOT}/data"],
                            "env": {"CONFIG": "${PLUGIN_ROOT}/config.json"}},
    }
    if with_http:
        servers["remote-api"] = {"type": "streamable-http",
                                 "url": "https://example.com/mcp"}
    (d / "mcp.json").write_text(json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": servers,
    }), encoding="utf-8")
    return d


class TestPluginImport:
    def test_import_dir_skills_and_stdio(self, tmp_path, _isolate):
        d = _mk_plugin(tmp_path, with_http=True)
        r = plugin_lib.import_plugin_dir(d, source="https://example.com/repo.git")
        assert r["plugin"] == "demo.tools"
        assert r["version"] == "1.2.0"
        assert "deploy" in r["skills"]
        assert "demo.tools__local-validator" in r["mcp_servers"]
        assert any("streamable-http" in s for s in r["skipped"])
        # 技能已入技能库（thirdparty + source 留痕）
        s = skills_lib.get_skill("deploy")
        assert s is not None and s.trust == "thirdparty"
        assert s.source == "agent-plugin:demo.tools@1.2.0"
        assert s.license == ""  # 技能自身 frontmatter 无 license
        # MCP 声明已记入 plugins_mcp.json，PLUGIN_ROOT 占位符已替换
        mcp = plugin_lib.load_plugin_stdio_servers()
        cfg = mcp["demo.tools__local-validator"]
        assert cfg["command"] == "./bin/validator"
        assert cfg["env"]["CONFIG"] == str(d.resolve()).replace("\\", "/") + "/config.json"
        assert cfg["env"]["PLUGIN_ROOT"] == str(d.resolve()).replace("\\", "/")
        # 插件清单
        plugs = plugin_lib.list_plugins()
        assert plugs[0]["name"] == "demo.tools"
        assert plugs[0]["mcp_servers"] == ["demo.tools__local-validator"]

    def test_import_missing_manifest(self, tmp_path, _isolate):
        d = tmp_path / "no-manifest"
        d.mkdir()
        with pytest.raises(ValueError, match="plugin.json"):
            plugin_lib.import_plugin_dir(d)

    def test_import_bad_schema(self, tmp_path, _isolate):
        d = tmp_path / "bad"
        d.mkdir()
        (d / "plugin.json").write_text('{"$schema": "https://evil.example/x", "name": "bad"}')
        with pytest.raises(ValueError, match="Agent Plugins 1.0"):
            plugin_lib.import_plugin_dir(d)

    def test_import_bad_name(self, tmp_path, _isolate):
        d = tmp_path / "bad-name"
        d.mkdir()
        (d / "plugin.json").write_text(json.dumps({
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
            "name": "UPPER CASE!",
        }))
        with pytest.raises(ValueError, match="插件名非法"):
            plugin_lib.import_plugin_dir(d)

    def test_remove_plugin_cascades(self, tmp_path, _isolate):
        d = _mk_plugin(tmp_path)
        plugin_lib.import_plugin_dir(d, source="x")
        assert skills_lib.get_skill("deploy") is not None
        assert plugin_lib.load_plugin_stdio_servers()
        ok = plugin_lib.remove_plugin("demo.tools")
        assert ok
        assert skills_lib.get_skill("deploy") is None  # 级联删除技能
        assert plugin_lib.load_plugin_stdio_servers() == {}  # MCP 声明清空
        assert plugin_lib.list_plugins() == []
        assert plugin_lib.remove_plugin("demo.tools") is False  # 不存在

    def test_remove_plugin_deletes_persisted_copy(self, tmp_path, _isolate):
        repo = tmp_path / "persist-repo"
        (repo / "skills" / "p-skill").mkdir(parents=True)
        (repo / "plugin.json").write_text(json.dumps({
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
            "name": "persist.plugin", "version": "1.0.0",
        }), encoding="utf-8")
        (repo / "skills" / "p-skill" / "SKILL.md").write_text(
            "---\nname: p-skill\ndescription: 持久化测试。\n---\n正文", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "init"], check=True)
        plugin_lib.import_plugin_from_git(str(repo))
        dest = plugin_lib._root() / "plugins" / "persist.plugin"
        assert dest.is_dir()
        assert plugin_lib.remove_plugin("persist.plugin")
        assert not dest.exists()

    def test_import_from_git_local_repo(self, tmp_path, _isolate):
        repo = tmp_path / "plugin-repo"
        (repo / "skills" / "git-skill").mkdir(parents=True)
        (repo / "plugin.json").write_text(json.dumps({
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
            "name": "git.plugin", "version": "0.1.0",
        }), encoding="utf-8")
        (repo / "skills" / "git-skill" / "SKILL.md").write_text(
            "---\nname: git-skill\ndescription: git 导入技能。Use when needed.\n---\n正文",
            encoding="utf-8")
        (repo / "mcp.json").write_text(json.dumps({
            "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
            "mcpServers": {"demo-server": {"type": "stdio", "command": "./bin/x"}},
        }), encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "init"], check=True)
        r = plugin_lib.import_plugin_from_git(str(repo))
        assert r["plugin"] == "git.plugin"
        assert "git-skill" in r["skills"]
        assert skills_lib.get_skill("git-skill") is not None
        assert skills_lib.get_skill("git-skill").source == f"agent-plugin:git.plugin@0.1.0"
        # 持久化副本：插件文件落 <项目>/plugins/<name>/，PLUGIN_ROOT 指向有效路径
        dest = plugin_lib._root() / "plugins" / "git.plugin"
        assert (dest / "plugin.json").is_file()
        mcp = plugin_lib.load_plugin_stdio_servers()
        assert mcp  # git 导入带 mcp.json 时 PLUGIN_ROOT 指向持久副本
        if mcp:
            root_abs = mcp[next(iter(mcp))]["env"]["PLUGIN_ROOT"]
            assert Path(root_abs).is_dir()

    def test_import_from_git_no_plugin(self, tmp_path, _isolate):
        repo = tmp_path / "plain-repo"
        repo.mkdir()
        (repo / "readme.md").write_text("not a plugin")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "init"], check=True)
        with pytest.raises(ValueError, match="plugin.json"):
            plugin_lib.import_plugin_from_git(str(repo))


class TestPluginMcpLoad:
    def test_mcp_servers_reads_empty(self, _isolate):
        assert plugin_lib.load_plugin_stdio_servers() == {}

    def test_mcp_servers_reads_recorded(self, tmp_path, _isolate):
        d = _mk_plugin(tmp_path)
        plugin_lib.import_plugin_dir(d)
        from app.mcp_servers import _plugin_stdio_servers
        assert "demo.tools__local-validator" in _plugin_stdio_servers()
