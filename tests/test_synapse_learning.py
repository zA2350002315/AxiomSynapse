"""突触权重（图路由学习）+ 技能自蒸馏 测试。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import distill, synapses  # noqa: E402
from synapse_agent.llm import LLMResult  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_synapses(tmp_path, monkeypatch):
    monkeypatch.setattr(synapses, "DB_PATH", tmp_path / "synapses.json")
    synapses.clear()
    synapses._SEEN.clear()
    yield
    synapses.clear()
    synapses._SEEN.clear()


def _ev(thread="t1", run=1):
    """构造一段事件流：llm → tool → llm（含边推导）。"""
    return [
        {"event": "run_start", "ts": "2026-08-20T00:00:00", "thread_id": thread},
        {"event": "node_start", "ts": "2026-08-20T00:00:01", "thread_id": thread, "node": "llm_node", "step": 0},
        {"event": "node_end", "ts": "2026-08-20T00:00:02", "thread_id": thread, "node": "llm_node", "step": 0, "status": "ok", "duration_ms": 100},
        {"event": "node_start", "ts": "2026-08-20T00:00:03", "thread_id": thread, "node": "tool_node", "step": 1},
        {"event": "node_end", "ts": "2026-08-20T00:00:04", "thread_id": thread, "node": "tool_node", "step": 1, "status": "error", "duration_ms": 50},
        {"event": "node_start", "ts": "2026-08-20T00:00:05", "thread_id": thread, "node": "llm_node", "step": 2},
        {"event": "node_end", "ts": "2026-08-20T00:00:06", "thread_id": thread, "node": "llm_node", "step": 2, "status": "ok", "duration_ms": 200},
        {"event": "run_end", "ts": "2026-08-20T00:00:07", "thread_id": thread, "status": "ok"},
    ]


class TestSynapseWeights:
    def test_ingest_derives_edges(self):
        n = synapses.ingest_events(_ev())
        assert n == 2  # llm>tool + tool>llm（run_end 不是 node_start 不计边）)
        st = synapses.stats()
        by = {s["from"] + ">" + s["to"]: s for s in st}
        assert by["llm_node>tool_node"]["count"] == 1 and by["llm_node>tool_node"]["ok"] == 1
        # tool_node 那次 status=error → 边记失败
        assert by["tool_node>llm_node"]["fail"] == 1

    def test_ingest_idempotent(self):
        evs = _ev()
        synapses.ingest_events(evs)
        synapses.ingest_events(evs)  # 重复喂不重复记账
        st = synapses.stats()
        assert sum(s["count"] for s in st) == 2  # 幂等：2 条边不重复

    def test_record_and_persist(self, tmp_path):
        synapses.record("a", "b", ok=True, duration_ms=10)
        synapses.record("a", "b", ok=False, duration_ms=20)
        synapses._persist()
        # 新"进程"加载
        synapses._LOADED = False
        synapses._WEIGHTS.clear()
        synapses._load()
        st = {s["from"] + ">" + s["to"]: s for s in synapses.stats()}
        assert st["a>b"]["count"] == 2 and st["a>b"]["ok_rate"] == 50.0

    def test_health_text(self):
        synapses.record("llm_node", "tool_node", ok=True, duration_ms=10)
        h = synapses.edge_health("llm_node", "tool_node")
        assert "突触" in h and "llm_node" in h
        assert synapses.edge_health("x", "y") == ""

    def test_health_summary(self):
        assert synapses.health_summary() == ""  # 无数据
        synapses.record("a", "b", ok=False, duration_ms=10)
        s = synapses.health_summary()
        assert "突触权重" in s and "a→b" in s


class TestDistill:
    def test_should_distill_gate(self):
        assert distill.should_distill(6, ["a", "b", "a"], ok=True) is True
        assert distill.should_distill(3, ["a", "b"], ok=True) is False   # 步骤太少
        assert distill.should_distill(6, ["a"], ok=True) is False        # 工具太少
        assert distill.should_distill(6, ["a", "b"], ok=False) is False  # 失败不蒸馏

    def test_parse_skill(self):
        body = """---
name: download-organizer
description: 分类整理下载目录
---
## 步骤
1. list_directory 列出文件
## 关键坑
- move_file 失败时先检查占用
"""
        p = distill._parse_skill(body)
        assert p and p["name"] == "download-organizer"
        assert "关键坑" in p["body"]
        assert distill._parse_skill("no frontmatter") is None

    def test_distill_creates_skill(self, tmp_path, monkeypatch):
        """LLM 生成 SKILL.md → 写入 .skills/ → 防重复。"""
        monkeypatch.setattr(skills_dir := __import__("app.skills_lib", fromlist=["_project_skills_dir"]),
                            "_project_skills_dir", lambda: tmp_path / ".skills")
        from app.skills_lib import get_skill, invalidate_cache
        invalidate_cache()

        class _Router:
            async def chat(self, messages, **kwargs):
                return LLMResult(content="""---
name: report-writer
description: 生成结构化报告
---
## 步骤
1. 用 db_query 查数据
2. 用 code_exec 统计
## 关键坑
- 数据为空时先查表结构
""", model="mock")

        class _State:
            step_count = 6
            final_output = "报告完成"
            scratchpad = {"tools_used": ["db_query", "code_exec"], "reflection_count": 0}
            messages = [{"role": "user", "content": "生成季度报告"}]

        s = asyncio.run(distill.distill_skill(_State(), _Router()))
        assert s and s.get("name") == "report-writer"
        assert get_skill("report-writer") is not None
        # 防重复：再蒸馏一次 → None
        assert asyncio.run(distill.distill_skill(_State(), _Router())) is None
