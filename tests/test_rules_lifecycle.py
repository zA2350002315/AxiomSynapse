"""规则生命周期（同源限制/失效淘汰/时间衰减）+ 睡眠巩固（记忆整理）测试。"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.rules as rules  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402


class TestRuleLifecycle:
    def test_same_source_replaces(self, tmp_path):
        """同 error_type 只保留最新一条（同源限制）。"""
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        rules.add("规则旧版：确认后要执行", error_type="confirm_no_execute")
        rules.add("规则新版：确认后必须立即执行写操作", error_type="confirm_no_execute")
        rs = rules.all_rules()
        assert len(rs) == 1
        assert "新版" in rs[0]["text"]
        assert rs[0]["error_type"] == "confirm_no_execute"
        rules.clear()

    def test_failure_removes_rule(self, tmp_path):
        """规则注入后仍犯同类错误 → 规则失效删除。"""
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        rules.add("用户确认后必须执行", error_type="confirm_no_execute")
        assert len(rules.all_rules()) == 1
        assert rules.note_failure("confirm_no_execute") is True
        assert rules.all_rules() == []
        rules.clear()

    def test_success_extends_rule(self, tmp_path):
        """任务成功 → 规则续命（last_hit 更新、hits 增加）。"""
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        rules.add("规则 A", error_type="t1")
        old_hit = rules.all_rules()[0]["last_hit"]
        rules.note_success()
        r = rules.all_rules()[0]
        assert r["hits"] >= 1
        assert r["last_hit"] >= old_hit
        rules.clear()

    def test_sweep_removes_stale(self, tmp_path, monkeypatch):
        """时间衰减：超期未验证的规则被遗忘。"""
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        rules.add("新鲜规则", error_type="fresh")
        rules.add("过期规则", error_type="stale")
        # 手动把 stale 的 last_hit 改旧
        rs = rules.all_rules()
        for x in rs:
            if x["error_type"] == "stale":
                rules._RULES["stale"]["last_hit"] = time.time() - 100 * 86400
        n = rules.sweep(max_age_days=14)
        assert n == 1
        assert [x["error_type"] for x in rules.all_rules()] == ["fresh"]
        rules.clear()

    def test_legacy_list_migrated(self, tmp_path):
        """旧版纯文本列表自动迁移。"""
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.RULES_PATH.write_text('["旧规则一", "旧规则二"]', encoding="utf-8")
        rules._LOADED = False
        rules.clear()  # 会先 _load 再清——验证迁移读取
        rules._LOADED = False
        rules.add("新规则", error_type="new")
        rules.clear()


class TestSleepConsolidate:
    def test_consolidate_decays_and_removes(self, tmp_path):
        """长期未用的低分记忆衰减；score<=0 淘汰。"""
        m = MemoryStore(tmp_path / "m.db")
        old = time.time() - 60 * 86400  # 60 天前
        import sqlite3
        c = sqlite3.connect(str(tmp_path / "m.db"))
        c.execute(
            "INSERT INTO memories (kind, content, importance, score, hit_count, created_at, last_used, source) "
            "VALUES ('fact', '久未使用的低分记忆', 2, 2.0, 0, ?, ?, 'agent')", (old, old))
        c.execute(
            "INSERT INTO memories (kind, content, importance, score, hit_count, created_at, last_used, source) "
            "VALUES ('fact', '久未使用的1分记忆', 1, 1.0, 0, ?, ?, 'agent')", (old, old))
        c.commit()
        c.close()
        res = m.consolidate(max_idle_days=30)
        assert res["decayed"] >= 1
        assert res["removed"] >= 1  # 1.0 - 1 = 0 → 淘汰
        rows = [x for x in m.all() if "久未使用" in x["content"]]
        assert len(rows) == 1  # 只剩衰减后的那条（2.0→1.0）

    def test_consolidate_boosts_high_hit(self, tmp_path):
        """高频命中 + 高分记忆被巩固（score 微升）。"""
        m = MemoryStore(tmp_path / "m2.db")
        import sqlite3
        c = sqlite3.connect(str(tmp_path / "m2.db"))
        c.execute(
            "INSERT INTO memories (kind, content, importance, score, hit_count, created_at, last_used, source) "
            "VALUES ('preference', '高频记忆', 4, 5.0, 5, ?, ?, 'user')",
            (time.time(), time.time()))
        c.commit()
        c.close()
        m.consolidate(max_idle_days=30)
        row = [x for x in m.all() if x["content"] == "高频记忆"][0]
        assert row["score"] > 5.0


class TestRuleRemove:
    """前端手动移除规则（用户认为过时/错误时）。"""

    def test_remove_single(self, tmp_path):
        import app.rules as rules
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        rules.add("规则 A", error_type="type_a")
        rules.add("规则 B", error_type="type_b")
        assert rules.remove("type_a") is True
        left = [r["error_type"] for r in rules.all_rules()]
        assert left == ["type_b"]
        assert rules.remove("type_a") is False  # 不存在
        rules.clear()
