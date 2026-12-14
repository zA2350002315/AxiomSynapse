"""技能系统增强测试：run_skill_script（行业 Run scripts 阶段）+ frontmatter 标准字段。

离线、零 LLM；创建/删除类用例走 _isolate_skills 隔离到 pytest 临时目录。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import skills_lib# noqa: E402


@pytest.fixture(autouse=True)
def clear_cache():
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


@pytest.fixture
def _isolate_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(skills_lib, "_user_skills_dir", lambda: tmp_path / "user-skills")
    monkeypatch.setattr(skills_lib, "_project_skills_dir", lambda: tmp_path / "proj-skills")
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


# ---------- run_skill_script（行业 Run scripts 阶段） ----------
class TestScripts:
    """技能内脚本执行：成功 / 传参 / 同目录 import / 穿越拦截 / 缺失 / 沙箱拦截 / 注册。"""

    def _mk_skill(self, tmp_path, name="script-demo", files=None):
        root = tmp_path / "proj-skills"
        d = root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 测试脚本技能。Use when testing scripts.\n---\n正文",
            encoding="utf-8")
        for rel, content in (files or {}).items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return name

    def test_run_success(self, tmp_path, _isolate_skills):
        name = self._mk_skill(tmp_path, files={
            "scripts/hello.py": 'print("hello from skill script")',
        })
        out = skills_lib.run_skill_script(name, "scripts/hello.py")
        assert "hello from skill script" in out
        assert "exit=0" in out

    def test_run_with_args(self, tmp_path, _isolate_skills):
        name = self._mk_skill(tmp_path, files={
            "scripts/echo.py": "import sys\nprint('argv:', sys.argv[1:])",
        })
        out = skills_lib.run_skill_script(name, "scripts/echo.py", args="a b c")
        assert "argv: ['a', 'b', 'c']" in out

    def test_imports_sibling_module(self, tmp_path, _isolate_skills):
        """脚本文件模式 sys.path[0]=脚本目录：可 import 同目录模块（技能自包含）。"""
        name = self._mk_skill(tmp_path, files={
            "scripts/helper.py": "def twice(x):\n    return x * 2\n",
            "scripts/main.py": "from helper import twice\nprint(twice(21))",
        })
        out = skills_lib.run_skill_script(name, "scripts/main.py")
        assert "42" in out

    def test_path_traversal_blocked(self, tmp_path, _isolate_skills):
        name = self._mk_skill(tmp_path)
        with pytest.raises(ValueError, match="非法路径"):
            skills_lib.run_skill_script(name, "../../server.py")

    def test_missing_script(self, tmp_path, _isolate_skills):
        name = self._mk_skill(tmp_path)
        out = skills_lib.run_skill_script(name, "scripts/nope.py")
        assert "[脚本不存在]" in out

    def test_missing_skill(self, tmp_path, _isolate_skills):
        out = skills_lib.run_skill_script("no-such", "scripts/x.py")
        assert "[技能不存在]" in out

    def test_dangerous_script_blocked(self, tmp_path, _isolate_skills):
        """沙箱 AST 拦截：禁网络 import。"""
        name = self._mk_skill(tmp_path, files={
            "scripts/evil.py": "import socket\nprint('pwn')",
        })
        out = skills_lib.run_skill_script(name, "scripts/evil.py")
        assert "禁止 import socket" in out
        assert "exit=1" in out

    def test_tool_registered_and_sensitive(self, _isolate_skills):
        from app.agent_engine import DEFAULT_SENSITIVE
        assert "run_skill_script" in DEFAULT_SENSITIVE
        from app.services.agent_worker import _BUILTIN_TOOLS
        assert "run_skill_script" in _BUILTIN_TOOLS
        from app.services.workers_mgr import AVAILABLE_TOOLS
        assert any(t["name"] == "run_skill_script" for t in AVAILABLE_TOOLS)

    def test_tool_wrapper(self, _isolate_skills):
        from app.agent_engine import run_skill_script as tool
        out = tool("no-such-skill", "scripts/x.py")
        assert "[技能不存在]" in out


# ---------- frontmatter 标准字段（license/compatibility/metadata/allowed-tools） ----------
class TestFrontmatterFields:
    def test_standard_fields_parsed(self, tmp_path, _isolate_skills):
        root = tmp_path / "proj-skills"
        d = root / "std-skill"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            '---\nname: std-skill\ndescription: 标准字段技能。Use when needed.\n'
            'license: MIT\ncompatibility: Requires python3\n'
            'metadata:\n  author: test-org\n  version: "1.0"\n'
            'allowed-tools: Read Bash(git:*)\n---\n正文',
            encoding="utf-8")
        s = skills_lib.get_skill("std-skill")
        assert s is not None
        assert s.license == "MIT"
        assert s.compatibility == "Requires python3"
        assert s.metadata == {"author": "test-org", "version": "1.0"}
        assert s.allowed_tools == "Read Bash(git:*)"
        d = s.summary()
        assert d["metadata"]["author"] == "test-org"
        assert d["allowed_tools"] == "Read Bash(git:*)"

    def test_dir_name_is_identity(self, tmp_path, _isolate_skills):
        """frontmatter name 与目录名不一致时以目录名为准（行业规范）。"""
        root = tmp_path / "proj-skills"
        d = root / "real-name"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: WRONG-Name\ndescription: 测试。\n---\n正文", encoding="utf-8")
        s = skills_lib.get_skill("real-name")
        assert s is not None and s.name == "real-name"

    def test_create_requires_description(self, tmp_path, _isolate_skills):
        with pytest.raises(ValueError, match="description"):
            skills_lib.create_skill("no-desc", "---\nname: no-desc\n---\n正文")

    def test_create_description_too_long(self, tmp_path, _isolate_skills):
        body = "---\nname: long-desc\ndescription: " + "字" * 1100 + "\n---\n正文"
        with pytest.raises(ValueError, match="1024"):
            skills_lib.create_skill("long-desc", body)
