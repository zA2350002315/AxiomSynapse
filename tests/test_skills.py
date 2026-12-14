"""技能系统（SKILL.md）测试 —— 离线、零 LLM。

覆盖：frontmatter 解析 / 扫描发现 / list/find 索引 / load 全文 / trust 分级 /
工具函数返回 / A2A 卡片 skills[] 合并。
"""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import skills_lib# noqa: E402
from app.agent_engine import find_skill, list_skills, load_skill, read_skill_file  # noqa: E402


@pytest.fixture(autouse=True)
def clear_cache():
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


@pytest.fixture
def _isolate_skills(tmp_path, monkeypatch):
    """创建/删除类测试隔离到 pytest 临时目录：不污染真实 ~/.synapse/skills/ 与项目 .skills/，
    也避开沙箱对真实目录删除的 SAFE_DELETE 拦截（临时目录残留无害）。"""
    monkeypatch.setattr(skills_lib, "_user_skills_dir", lambda: tmp_path / "user-skills")
    monkeypatch.setattr(skills_lib, "_project_skills_dir", lambda: tmp_path / "proj-skills")
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


@pytest.fixture(autouse=True)
def _seed_skills(tmp_path, monkeypatch):
    """CI 全新检出没有 .skills/（被 .gitignore 忽略、从未提交），扫描类测试必须自包含：
    把技能目录隔离到临时路径，并植入 doc-coauthoring 种子技能，避免依赖本地/未提交数据。"""
    proj = tmp_path / "proj-skills"
    user = tmp_path / "user-skills"
    monkeypatch.setattr(skills_lib, "_user_skills_dir", lambda: user)
    monkeypatch.setattr(skills_lib, "_project_skills_dir", lambda: proj)
    skills_lib._CACHE.clear()
    seed = proj / "doc-coauthoring"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "SKILL.md").write_text(
        "---\nname: doc-coauthoring\n"
        "description: documentation/specs/proposals co-authoring helper\n"
        "license: MIT\n---\n"
        "doc-coauthoring 正文\n",
        encoding="utf-8",
    )
    yield
    skills_lib._CACHE.clear()


# ---------- frontmatter 解析 ----------
class TestFrontmatter:
    def test_simple_fields(self):
        text = "---\nname: foo-bar\ndescription: 做某事\nlicense: MIT\n---\n正文"
        m = skills_lib._parse_frontmatter(text)
        assert m["name"] == "foo-bar"
        assert m["description"] == "做某事"
        assert m["license"] == "MIT"

    def test_multiline_description(self):
        text = "---\nname: x\ndescription: |\n  第一行\n  第二行\n---\n正文"
        m = skills_lib._parse_frontmatter(text)
        assert m["description"] == "第一行\n第二行"

    def test_no_frontmatter(self):
        assert skills_lib._parse_frontmatter("只有正文") == {}

    def test_quoted_value(self):
        m = skills_lib._parse_frontmatter('---\nname: "a b"\n---\n')
        assert m["name"] == "a b"


# ---------- 扫描 / 索引 / 加载（用真实种子技能 .skills/） ----------
class TestScan:
    def test_seed_skill_found(self):
        lst = skills_lib.list_skills()
        names = [s["name"] for s in lst]
        assert "doc-coauthoring" in names, f"种子技能未发现：{names}"

    def test_seed_skill_is_local(self):
        s = skills_lib.get_skill("doc-coauthoring")
        assert s is not None
        assert s.trust == "local"

    def test_summary_shape(self):
        s = skills_lib.get_skill("doc-coauthoring")
        d = s.summary()
        for k in ("name", "description", "trust", "lines", "files", "dir"):
            assert k in d
        assert "body" not in d  # L0 索引不带全文

    def test_load_full_text(self):
        body = skills_lib.load_skill_text("doc-coauthoring")
        assert body is not None
        assert "doc-coauthoring" in body  # 全文加载应含 name frontmatter

    def test_get_missing_returns_none(self):
        assert skills_lib.get_skill("no-such-skill") is None
        assert skills_lib.load_skill_text("no-such-skill") is None

    def test_find_by_keyword(self):
        # 关键词命中 doc-coauthoring 描述（"documentation/specs/proposals"），中文"纪要"匹配不到
        hits = skills_lib.find_skills("documentation")
        assert any(s["name"] == "doc-coauthoring" for s in hits)
        assert skills_lib.find_skills("zzz-none") == []

    def test_find_empty_query_lists_all(self):
        assert len(skills_lib.find_skills("")) == len(skills_lib.list_skills())

    def test_read_skill_file_traversal_blocked(self):
        s = skills_lib.get_skill("doc-coauthoring")
        assert s is not None
        with pytest.raises(ValueError, match="非法路径"):
            skills_lib.read_skill_file("doc-coauthoring", "../../server.py")
        assert skills_lib.read_skill_file("doc-coauthoring", "no-such-file.md") is None


# ---------- 工具函数（Agent 视角） ----------
class TestTools:
    def test_list_skills_tool(self):
        out = list_skills()  # 返回 str（含全部技能 name 列表文本，2026-08-28 设计）
        assert "doc-coauthoring" in out

    def test_find_skill_tool(self):
        out = find_skill("协作")  # 工具返回 str；命中为空时返回 "(无匹配技能)" 提示
        assert "doc-coauthoring" in out or "无匹配" in out

    def test_load_skill_tool(self):
        out = load_skill("doc-coauthoring")
        assert "doc-coauthoring" in out

    def test_load_skill_tool_missing(self):
        assert "未找到技能" in load_skill("nope")

    def test_load_skill_in_sensitive(self):
        from app.agent_engine import DEFAULT_SENSITIVE
        assert "load_skill" in DEFAULT_SENSITIVE

    def test_skills_tools_registered_in_worker_avail(self):
        from app.services.workers_mgr import AVAILABLE_TOOLS
        names = [t["name"] for t in AVAILABLE_TOOLS]
        assert {"find_skill", "load_skill", "list_skills", "read_skill_file"} <= set(names)

    def test_read_skill_file_tool_returns_text(self):
        out = read_skill_file("doc-coauthoring", "SKILL.md")
        assert "doc-coauthoring" in out

    def test_read_skill_file_tool_traversal_blocked(self):
        out = read_skill_file("doc-coauthoring", "../../server.py")
        assert "非法路径" in out or "未找到文件" in out


# ---------- 管理操作（create / update / delete） ----------
class TestManage:
    pytestmark = pytest.mark.usefixtures("_isolate_skills")
    def _body(self, name, desc):
        return f"---\nname: {name}\ndescription: {desc}\n---\n正文内容"

    def test_create_read_delete_roundtrip(self):
        skills_lib.create_skill("tmp-skill-x", self._body("tmp-skill-x", "临时测试技能"))
        try:
            s = skills_lib.get_skill("tmp-skill-x")
            assert s is not None and s.description == "临时测试技能"
            assert "正文内容" in s.body
        finally:
            assert skills_lib.delete_skill("tmp-skill-x") is True
        assert skills_lib.get_skill("tmp-skill-x") is None

    def test_update_overwrites(self):
        skills_lib.create_skill("tmp-skill-y", self._body("tmp-skill-y", "v1"))
        try:
            skills_lib.update_skill("tmp-skill-y", self._body("tmp-skill-y", "v2 更新版"))
            s = skills_lib.get_skill("tmp-skill-y")
            assert s.description == "v2 更新版"
        finally:
            skills_lib.delete_skill("tmp-skill-y")

    def test_create_duplicate_raises(self):
        skills_lib.create_skill("tmp-skill-z", self._body("tmp-skill-z", "d"))
        try:
            with pytest.raises(ValueError, match="已存在"):
                skills_lib.create_skill("tmp-skill-z", self._body("tmp-skill-z", "d2"))
        finally:
            skills_lib.delete_skill("tmp-skill-z")

    def test_illegal_name_rejected(self):
        with pytest.raises(ValueError):
            skills_lib.create_skill("../evil", "---\nname: x\n---\n")
        with pytest.raises(ValueError):
            skills_lib.create_skill("UPPER Case", "---\nname: x\n---\n")

    def test_delete_missing_returns_false(self):
        assert skills_lib.delete_skill("no-such-skill") is False


# ---------- 导入（git / skills.sh 生态入口，trust=thirdparty） ----------
class TestImport:
    pytestmark = pytest.mark.usefixtures("_isolate_skills")
    def _make_repo(self, tmp_path, name="demo-skill"):
        d = tmp_path / name
        (d / "references").mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 演示技能\n---\n# 正文\n按流程做。\n",
            encoding="utf-8")
        (d / "references" / "ref.md").write_text("参考资料", encoding="utf-8")
        (d / "scripts").mkdir()
        (d / "scripts" / "run.py").write_text("print('hi')", encoding="utf-8")
        return d

    def test_import_dir_injects_thirdparty_and_source(self, tmp_path):
        src = self._make_repo(tmp_path)
        s = skills_lib.import_skill_dir(src, name="demo-skill", source="https://github.com/x/y")
        assert s["trust"] == "thirdparty"
        assert s["name"] == "demo-skill"
        # 子文件保留（references/scripts）
        assert "references/ref.md" in s["files"] and "scripts/run.py" in s["files"]
        # frontmatter 注入 source
        body = (skills_lib._user_skills_dir() / "demo-skill" / "SKILL.md").read_text(encoding="utf-8")
        assert "trust: thirdparty" in body and "source: https://github.com/x/y" in body
        # 清理
        skills_lib.delete_skill("demo-skill")

    def test_import_dir_default_name_from_dir(self, tmp_path):
        src = self._make_repo(tmp_path, "auto-name")
        s = skills_lib.import_skill_dir(src)
        assert s["name"] == "auto-name"
        skills_lib.delete_skill("auto-name")

    def test_import_duplicate_raises(self, tmp_path):
        src = self._make_repo(tmp_path, "dup-skill")
        skills_lib.import_skill_dir(src, name="dup-skill")
        try:
            with pytest.raises(ValueError, match="已存在"):
                skills_lib.import_skill_dir(src, name="dup-skill")
        finally:
            skills_lib.delete_skill("dup-skill")

    def test_import_non_skill_dir_raises(self, tmp_path):
        with pytest.raises(ValueError, match="SKILL.md"):
            skills_lib.import_skill_dir(tmp_path / "no-md")

    def test_git_import_local_repo(self, tmp_path):
        import subprocess
        if not shutil.which("git"):
            pytest.skip("环境无 git")
        repo = tmp_path / "gitrepo"
        repo.mkdir()
        self._make_repo(repo, "git-skill")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "init"], check=True)
        imported = skills_lib.import_skill_from_git(str(repo), source="local-test")
        assert imported and imported[0]["name"] == "git-skill"
        assert imported[0]["trust"] == "thirdparty"
        skills_lib.delete_skill("git-skill")

    def test_imported_skill_loads_via_tool(self, tmp_path):
        src = self._make_repo(tmp_path, "imp-tool")
        skills_lib.import_skill_dir(src, name="imp-tool")
        try:
            out = load_skill("imp-tool")
            assert "正文" in out
            from app.agent_engine import DEFAULT_SENSITIVE
            assert "load_skill" in DEFAULT_SENSITIVE
        finally:
            skills_lib.delete_skill("imp-tool")


# ---------- A2A 卡片合并 ----------
class TestA2ACard:
    def test_card_contains_skill_entry(self):
        from app.a2a.server import build_agent_card
        card = build_agent_card(None, "http://127.0.0.1:8765")
        names = {s["name"] for s in card.get("skills", [])}
        assert "doc-coauthoring" in names
        entry = next(s for s in card["skills"] if s["name"] == "doc-coauthoring")
        assert entry["tags"] == ["skill", "local"]
