# -*- coding: utf-8 -*-
"""技能生命周期：使用统计 + 蒸馏技能淘汰（防技能库无限膨胀）。"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import skills_lib# noqa: E402


@pytest.fixture
def _isolate(tmp_path, monkeypatch):
    """隔离：技能目录 + 使用索引都落临时目录。"""
    monkeypatch.setattr(skills_lib, "_user_skills_dir", lambda: tmp_path / "user-skills")
    monkeypatch.setattr(skills_lib, "_project_skills_dir", lambda: tmp_path / "proj-skills")
    monkeypatch.setattr(skills_lib, "_usage_path", lambda: tmp_path / "skills_usage.json")
    skills_lib._CACHE.clear()
    yield
    skills_lib._CACHE.clear()


def _mk_skill(name: str, source: str = "local", body: str = None) -> str:
    """在项目技能目录建技能。返回技能名。"""
    import app.services.skills_lib as sl
    d = sl._project_skills_dir() / name
    d.mkdir(parents=True, exist_ok=True)
    b = body or (
        f"---\nname: {name}\ndescription: 测试技能 {name}。Use when needed.\n"
        f"source: {source}\n---\n正文"
    )
    (d / "SKILL.md").write_text(b, encoding="utf-8")
    return name


class TestSkillUsage:
    """使用统计：note_skill_used 记录 hits/last_used。"""

    def test_note_and_read(self, _isolate, tmp_path):
        _mk_skill("demo-a")
        skills_lib.note_skill_used("demo-a")
        skills_lib.note_skill_used("demo-a")
        u = skills_lib.skill_usage()
        assert u["demo-a"]["hits"] == 2
        assert u["demo-a"]["last_used"] > 0

    def test_usage_isolated_per_project(self, _isolate, tmp_path):
        """使用索引落在项目目录（skills_usage.json）。"""
        _mk_skill("demo-b")
        skills_lib.note_skill_used("demo-b")
        assert (tmp_path / "skills_usage.json").is_file()


class TestPruneDistilled:
    """蒸馏技能淘汰：超上限删最久未用；闲置+未命中删；用户技能不删。"""

    def test_over_limit_prunes_least_used(self, _isolate, tmp_path):
        for i in range(4):
            _mk_skill(f"dist{i}", source="distill")
        skills_lib.note_skill_used("dist0")
        skills_lib.note_skill_used("dist1")
        # 上限 3：超 1 个 → 淘汰最久未用（dist2/dist3 未用，last_used=0）
        removed = skills_lib.prune_distilled(max_skills=3)
        assert removed == 1
        assert skills_lib.get_skill("dist0") is not None  # 用过的保留
        assert skills_lib.get_skill("dist1") is not None
        assert skills_lib.get_skill("dist2") is None or skills_lib.get_skill("dist3") is None

    def test_idle_unused_pruned(self, _isolate, tmp_path):
        _mk_skill("old-dist", source="distill")
        # 伪造旧使用记录（30 天前创建、从未命中）
        import json
        (tmp_path / "skills_usage.json").write_text(
            json.dumps({"old-dist": {"hits": 0, "created": time.time() - 31 * 86400,
                                     "last_used": time.time() - 31 * 86400}}),
            encoding="utf-8")
        removed = skills_lib.prune_distilled(idle_days=30)
        assert removed == 1
        assert skills_lib.get_skill("old-dist") is None

    def test_user_imported_not_pruned(self, _isolate, tmp_path):
        """用户导入/手写技能（source != distill）不受淘汰影响。"""
        _mk_skill("user-skill", source="")  # 手写无 source
        _mk_skill("imp-skill", source="git:https://x")  # git 导入
        removed = skills_lib.prune_distilled(max_skills=0)  # 上限 0 也删不到它们
        assert removed == 0
        assert skills_lib.get_skill("user-skill") is not None
        assert skills_lib.get_skill("imp-skill") is not None

    def test_summary_has_source(self, _isolate, tmp_path):
        _mk_skill("with-src", source="distill")
        s = skills_lib.get_skill("with-src")
        assert s.source == "distill"
        assert s.summary()["source"] == "distill"


class TestDistillTagging:
    """distill 生成技能带 source=distill 标记（供淘汰识别）。"""

    def test_inject_trust_sets_source(self, _isolate, tmp_path):
        body = "---\nname: distilled-skill\ndescription: 蒸馏技能。Use when needed.\n---\n正文"
        injected = skills_lib._inject_trust(body, trust="local", source="distill")
        assert "source: distill" in injected
        # 写入后 source 正确读取
        d = skills_lib._project_skills_dir() / "distilled-skill"
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(injected, encoding="utf-8")
        assert skills_lib.get_skill("distilled-skill").source == "distill"
