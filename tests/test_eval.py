"""eval 基准框架测试 —— 离线，不调 LLM。

覆盖：任务集定义完整性 / grader 判定逻辑 / offline 跑分器 / 汇总与报告生成 / README marker 更新。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval import run_eval  # noqa: E402
from eval.tasks import EVAL_TASKS, contain, regex  # noqa: E402


# ---------- 任务集定义完整性 ----------
class TestTasks:
    def test_all_tasks_have_required_fields(self):
        for t in EVAL_TASKS:
            assert t["id"] and t["name"] and t["prompt"]
            assert callable(t["check"]), f"{t['id']} 缺 check"

    def test_ids_unique(self):
        ids = [t["id"] for t in EVAL_TASKS]
        assert len(ids) == len(set(ids))

    def test_cover_domains(self):
        names = " ".join(t["name"] for t in EVAL_TASKS)
        for kw in ("常识", "数学", "工具", "技能", "逻辑", "组合"):
            assert kw in names, f"缺少 {kw} 类任务"


# ---------- grader ----------
class TestGrader:
    def test_contain_hit_and_miss(self):
        g = contain("北京")
        assert g("中国的首都是北京")
        assert not g("中国的首都是南京")

    def test_contain_any_keyword(self):
        g = contain("珠穆朗玛", "8848")
        assert g("答案：珠峰 8848 米")
        assert g("8848.86 米")
        assert not g("泰山")

    def test_contain_case_insensitive(self):
        g = contain("H2O")
        assert g("水的化学式是 h2o")
        assert g("H₂O")

    def test_contain_ignores_spaces(self):
        g = contain("391")
        assert g("答案是 3 9 1")

    def test_regex_grader(self):
        g = regex(r"\b1024\b")
        assert g("结果是 1024")
        assert not g("结果是 10240")


# ---------- offline 跑分 + 报告 ----------
class TestRunner:
    def test_offline_success(self):
        # 万能回复：覆盖每个任务 grader 至少一个关键词（内容假没关系，测 runner 框架）
        wild = "北京 珠穆朗玛 8848 h2o 391 18 1024 deepseek 行动项 espanys 123"
        ok_ids = [t["id"] for t in EVAL_TASKS]
        client = run_eval.OfflineClient(fake_reply=wild, ok_ids=ok_ids)
        rows = run_eval.run_eval(client, EVAL_TASKS, model="mock")
        assert len(rows) == len(EVAL_TASKS)
        assert all(r["ok"] for r in rows)
        assert all(r["tokens"]["total_tokens"] == 620 for r in rows)

    def test_offline_failures_detected(self):
        client = run_eval.OfflineClient(ok_ids=[])
        rows = run_eval.run_eval(client, EVAL_TASKS, model="mock")
        assert not any(r["ok"] for r in rows)

    def test_summary_math(self):
        rows = [
            {"ok": True, "duration_s": 2.0, "tokens": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600}},
            {"ok": False, "duration_s": 4.0, "tokens": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600}},
        ]
        s = run_eval.summarize(rows)
        assert s["tasks"] == 2 and s["passed"] == 1
        assert s["success_rate"] == 0.5
        assert s["avg_duration_s"] == 3.0
        assert s["avg_total_tokens"] == 600
        assert s["total_cost_yuan"] > 0

    def test_render_markdown_has_table(self):
        rows = [
            {"id": "a", "name": "任务A", "ok": True, "duration_s": 1.5,
             "tokens": {"total_tokens": 100}, "tools_used": ["http_get"], "step_count": 2},
            {"id": "b", "name": "任务B", "ok": False, "duration_s": 2.5,
             "tokens": {"total_tokens": 200}, "tools_used": [], "step_count": 1},
        ]
        meta = {"ts": "2026-08-20", "model": "mock", "tasks": 2,
                "success_rate": 0.5, "avg_duration_s": 2.0, "avg_total_tokens": 150,
                "total_cost_yuan": 0.002}
        md = run_eval.render_markdown(rows, meta)
        assert "成功率" in md and "50.0%" in md
        assert "任务A" in md and "✅" in md and "❌" in md

    def test_update_readme_marker(self, tmp_path):
        readme = tmp_path / "README.md"
        readme.write_text("# SynapseAgent\n\n正文内容\n", encoding="utf-8")
        run_eval.README_FILE = readme
        try:
            ok = run_eval.update_readme("## 摘要\n\n| 指标 | 值 |\n|---|---|\n| 成功率 | 80% |")
            assert ok
            text = readme.read_text(encoding="utf-8")
            assert "评估基准" in text
            assert run_eval.README_MARK[0] in text and run_eval.README_MARK[1] in text
            # 二次更新应替换而非追加
            run_eval.update_readme("## 摘要2\n\n| 指标 | 值 |\n|---|---|\n| 成功率 | 90% |")
            text2 = readme.read_text(encoding="utf-8")
            assert "摘要2" in text2 and "摘要\n" not in text2
        finally:
            run_eval.README_FILE = ROOT / "README.md"


# ---------- 成本估算 ----------
class TestCost:
    def test_cost_zero_without_tokens(self):
        assert run_eval.estimate_cost({}) == 0.0

    def test_cost_positive(self):
        c = run_eval.estimate_cost({"prompt_tokens": 1000, "completion_tokens": 500})
        assert c == pytest.approx((1000 * 2 + 500 * 8) / 1_000_000)

    def test_cache_hit_discount(self):
        c = run_eval.estimate_cost({"prompt_tokens": 1000, "cache_hit_tokens": 800,
                                    "completion_tokens": 500})
        miss = 200 * 2 / 1_000_000
        hit = 800 * 0.5 / 1_000_000
        out = 500 * 8 / 1_000_000
        assert c == pytest.approx(miss + hit + out)
