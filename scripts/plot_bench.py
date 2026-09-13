"""把 build/bench_multi.json 绘成对比图（SVG，README 引用）。

运行：python scripts/plot_bench.py
依赖：matplotlib（仅开发/绘图用，非运行时依赖）
"""
import json, os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rows = json.load(open(os.path.join(REPO, "build", "bench_multi.json"), encoding="utf-8"))
rounds = [r["round"] for r in rows]
loop_t = [r["loop"]["elapsed_s"] for r in rows]
prog_t = [r["program"]["elapsed_s"] for r in rows]
loop_k = [r["loop"]["total_tokens"] for r in rows]
prog_k = [r["program"]["total_tokens"] for r in rows]

C_LOOP, C_PROG = "#9aa4b2", "#3b82f6"
x = np.arange(len(rounds))
w = 0.38

fig, axes = plt.subplots(1, 2, figsize=(12, 4.6), dpi=150)

ax = axes[0]
b1 = ax.bar(x - w/2, loop_t, w, label="Default loop", color=C_LOOP)
b2 = ax.bar(x + w/2, prog_t, w, label="Compiled program", color=C_PROG)
ax.set_xticks(x); ax.set_xticklabels([f"R{n}" for n in rounds])
ax.set_ylabel("Elapsed time (s)")
ax.set_title("Wall-clock latency per round")
ax.axhline(np.mean(loop_t), ls="--", lw=1, color=C_LOOP, alpha=.8)
ax.axhline(np.mean(prog_t[1:]), ls="--", lw=1, color=C_PROG, alpha=.8)
for b in list(b1) + list(b2):
    ax.annotate(f"{b.get_height():.0f}", (b.get_x()+b.get_width()/2, b.get_height()),
                ha="center", va="bottom", fontsize=7)
ax.legend(frameon=False, fontsize=8, loc="upper right")

ax = axes[1]
b1 = ax.bar(x - w/2, loop_k, w, label="Default loop", color=C_LOOP)
b2 = ax.bar(x + w/2, prog_k, w, label="Compiled program", color=C_PROG)
ax.set_xticks(x); ax.set_xticklabels([f"R{n}" for n in rounds])
ax.set_ylabel("Total tokens")
ax.set_title("Token usage per round")
ax.set_yscale("log")
for b in list(b1) + list(b2):
    ax.annotate(f"{b.get_height()/1000:.1f}k", (b.get_x()+b.get_width()/2, b.get_height()),
                ha="center", va="bottom", fontsize=7)
ax.legend(frameon=False, fontsize=8, loc="upper right")

fig.suptitle("Default loop vs compiled program  (R1 program = first run incl. compile; R2-R5 = reuse)",
             fontsize=10)
fig.tight_layout(rect=(0, 0, 1, 0.95))
out = os.path.join(REPO, "docs", "perf_loop_vs_program.svg")
fig.savefig(out, bbox_inches="tight")
print("SAVED", out)
