"""隔离验证：credit 决策信用双向记账修复（不碰生产 synapses.json）。"""
import os
import sys
import tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp(prefix="synapse_verify_"))
os.environ["SA_SYNAPSE_DB"] = str(tmp / "synapses.json")
sys.path.insert(0, r"D:\Agent\synapse-agent")

from app import credit, synapses

fails = []

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)

# ---- 1. 成功 + decisions_taken → 决策 ok 记账 ----
msgs_ok = [
    {"role": "user", "content": "查一下A股行情然后写入 report.txt"},
    {"role": "assistant", "tool_calls": [
        {"function": {"name": "http_get", "arguments": "{}"}, "id": "c1"},
        {"function": {"name": "write_file", "arguments": "{}"}, "id": "c2"},
    ]},
    {"role": "tool", "tool_call_id": "c1", "content": "ok data"},
    {"role": "tool", "tool_call_id": "c2", "content": "written"},
]
taken = [("D1", "end"), ("D2", "revise")]
r = credit.analyze_trajectory(msgs_ok, 1.0, decisions_taken=taken)
check("success: D1.end ok=1", synapses.decision_stat("D1", "end")["count"] == 1
      and synapses.decision_stat("D1", "end")["ok_rate"] == 1.0)
check("success: D2.revise ok=1", synapses.decision_stat("D2", "revise")["ok_rate"] == 1.0)

# ---- 2. unfinished + 实际走过 end → D1.end fail 记账 ----
taken_f = [("D1", "end"), ("D3", "give_up")]
credit.penalize_edges([], note="t", error_type="unfinished", decisions_taken=taken_f)
check("unfinished: D1.end fail recorded",
      synapses.decision_stat("D1", "end")["count"] == 2)
check("unfinished: D3.give_up fail recorded",
      synapses.decision_stat("D3", "give_up")["count"] == 1
      and synapses.decision_stat("D3", "give_up")["ok_rate"] == 0.0)

# ---- 3. unfinished + 实际走 reflect → 不扣 end（取消硬编码归因）----
credit.penalize_edges([], note="t", error_type="unfinished",
                      decisions_taken=[("D1", "reflect")])
check("unfinished w/ reflect taken: D1.end count unchanged",
      synapses.decision_stat("D1", "end")["count"] == 2)

# ---- 4. 未传 decisions_taken（生产静态路由）→ 不写决策表 ----
before = synapses.decision_stat("D1", "end")["count"]
credit.penalize_edges(["llm_node>final_node"], note="t", error_type="unfinished")
check("no decisions_taken: D1 untouched",
      synapses.decision_stat("D1", "end")["count"] == before)

# ---- 5. error_type 恢复生效：unknown_tool 罚 8 次边 ----
w0 = synapses.edge_stat("llm_node>tool_node")["count"]
credit.penalize_edges(["llm_node>tool_node"], note="t", error_type="unknown_tool",
                      decisions_taken=[])
check("unknown_tool penalizes edge x8",
      synapses.edge_stat("llm_node>tool_node")["count"] == w0 + 8)

# ---- 6. best_choice 滞回：end 样本充分且劣于默认时才切（此处 verify 不切默认路径安全）----
check("best_choice D1 stays None (end is default)",
      synapses.best_choice("D1", ["reflect", "end"]) is None)

print("\n" + ("ALL PASS" if not fails else f"FAILED: {fails}"))
sys.exit(1 if fails else 0)
