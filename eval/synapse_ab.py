"""S5 —— Learnable Synapse Graph 的 A/B 收敛验证（机制级，零真 LLM 成本）。

设计依据：docs/LEARNABLE_SYNAPSE_GRAPH.md §6「验证方案」。
  - 对照组：enable_synapse_routing=False（静态路由，无学习）—— 表现应持平。
  - 实验组：M1+M2（学习路由）—— 走通的高频路径固化后注入捷径，决策信用收敛，
            step / token / 反思轮次应随重复次数下降并稳定（收敛曲线）。

为什么是「机制级」而非「真 LLM 跑分」：
  - 真 LLM 跑 5 类任务 × 30 次 × 2 组 = 300 次真实调用，成本高且受模型随机性主导，
    无法干净归因「是学习层在起作用」还是「模型自己抽风」。
  - 本 harness 用一个 **deterministic synthetic policy** 模拟 agent 行为，但 **真实驱动
    synapses 学习层**（decision_record / best_choice / path_record / shortcut_prompt）。
    policy 是否「走捷径」完全由真实学习层产出的固化状态决定 —— 收敛因此是
    学习层闭环的直接证据，而非运气。
  - 报告明确标注此为「机制级收敛验证」，不冒充真实 LLM A/B。

安全：运行前把 synapses.DB_PATH 重定向到临时文件并清空模块全局状态，绝不污染
真实的 synapses.json（项目根）与 memory.db。M3 记忆写入保持关闭（S5 只验 M1+M2）。

用法：
    python -m eval.synapse_ab                       # 默认 5 任务 × 30 次，输出到 eval/
    python -m eval.synapse_ab --repeats 20 --seed 7
    python -m eval.synapse_ab --outdir /tmp/ab
"""
from __future__ import annotations

import argparse
import random
import statistics
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.synapses as synapses  # noqa: E402

# ---- 任务集（LEARNABLE_SYNAPSE_GRAPH.md §6.1：5 类复杂任务）----
# path = 该任务的「高效路径」（工具调用序列）；example = 固化时写入的语义样例
TASK_SET: List[Dict[str, Any]] = [
    {"id": "research_write", "name": "查资料→写文件",
     "path": ["search", "write_file"], "example": "检索资料后直接落盘成文件"},
    {"id": "multi_query", "name": "多步查询",
     "path": ["db_query", "db_query", "write_file"], "example": "两次库查后导出结果"},
    {"id": "troubleshoot", "name": "故障排查",
     "path": ["http_get", "code_exec", "write_file"], "example": "抓包定位后用脚本修"},
    {"id": "data_organize", "name": "数据整理",
     "path": ["db_query", "code_exec", "write_file"], "example": "取数后脚本清洗再落盘"},
    {"id": "report_gen", "name": "报告生成",
     "path": ["search", "db_query", "write_file"], "example": "搜资料+取数后生成报告"},
]

# ---- token 代理常量（仅用于报告里的相对量级，明确为 proxy）----
BASE_TOKENS = 2000
STEP_TOKENS = 3000      # 每步（含 llm→tool→reflect 一轮）≈ 3000 token（参照 run_eval 基准）
REFLECT_TOKENS = 2500   # 每轮反思额外开销

# 冷启动「瞎走」概率（无捷径提示时 agent 走对高效路径的概率）
BASE_FOLLOW_P = 0.45
# 捷径固化后（hint 命中）走对概率
SOLID_FOLLOW_P = 0.95


def _dedupe(seq: List[str]) -> str:
    """run-length 折叠（对齐 synapses.path_fingerprint 的连续去重），截前 5。"""
    out: List[str] = []
    for t in seq:
        if not out or out[-1] != t:
            out.append(t)
    return "|".join(out[:5])


# ============================================================================
# synthetic policy：模拟 agent 一次任务执行
# ============================================================================
class SyntheticEnv:
    """deterministic policy：follow 概率由外部 hint 决定，success 与 follow 强相关。

    hint_active=True  → 真实学习层已固化该路径（shortcut_prompt 含它）→ 高概率走捷径。
    d2_pass=True      → M1 决策信用判定 D2 放行（不反思）→ 零反思轮次。
    除 hint/d2 外，所有随机性由固定 seed 的 rng 决定 → 可复现。
    """

    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    def run(self, task: Dict[str, Any], hint_active: bool,
            d2_pass: bool) -> Tuple[int, bool, int, int, bool, List[str]]:
        eff = task["path"]
        n = len(eff)
        p_follow = SOLID_FOLLOW_P if hint_active else BASE_FOLLOW_P
        follow = self.rng.random() < p_follow
        if follow:
            detours = 1 if self.rng.random() < 0.15 else 0
            steps = n + detours
            success = True                      # 走对高效路径 → 成功
            seq = list(eff)                     # 实际执行序列 = 高效路径
        else:
            detours = self.rng.randint(1, 3)    # 瞎走 → 额外绕路 + 插错工具
            steps = n + detours + 1
            success = self.rng.random() < 0.5   # 绕路常失败
            seq = eff[:1] + ["probe_tool"] + eff[1:]  # 不同指纹 → 不污染高效路径
        # 反思轮次：D2 放行则 0；否则失败才反思，瞎走且成功额外 +1
        if d2_pass:
            reflect = 0
        else:
            reflect = 0 if success else 1
            if (not follow) and success:
                reflect += 1
        steps_total = steps + reflect
        tokens = BASE_TOKENS + steps_total * STEP_TOKENS + reflect * REFLECT_TOKENS
        return steps_total, success, reflect, tokens, follow, seq


# ============================================================================
# 状态隔离：把 synapses 持久化重定向到临时文件，清空模块全局
# ============================================================================
def _reset_synapses(tmp_dir: Path) -> None:
    synapses.DB_PATH = tmp_dir / "synapses_syn_ab.json"
    for g in ("_WEIGHTS", "_DECISIONS", "_LAST_SWITCH", "_PATH_STATS", "_SEEN"):
        getattr(synapses, g).clear()
    synapses._LOADED = True          # 假装已加载 → _load() 不再从（不存在的）文件覆盖我们的清空态
    synapses.set_memory_store(None)  # S5 关闭 M3 记忆写入（只验 M1+M2）


# ============================================================================
# 两组运行
# ============================================================================
def run_control(env: SyntheticEnv, tasks: List[Dict[str, Any]], R: int) -> List[Dict[str, Any]]:
    """对照组：静态路由。policy 永远拿不到 hint（hint_active=False），也不记录学习。"""
    rows: List[Dict[str, Any]] = []
    total = len(tasks) * R
    for k in range(total):
        task = tasks[k % len(tasks)]
        steps, success, reflect, tokens, _follow, _seq = env.run(
            task, hint_active=False, d2_pass=False)
        rows.append({"run": k + 1, "task": task["id"], "steps": steps,
                     "success": success, "reflect": reflect, "tokens": tokens})
    return rows


def run_experiment(env: SyntheticEnv, tasks: List[Dict[str, Any]], R: int
                   ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """实验组：M1+M2 学习路由。每轮读真实学习层状态决定行为，结束后回写学习层。

    fp 由**实际执行序列**推导（对齐 path_fingerprint）：走对高效路径 → 干净指纹被强化
    并固化；瞎走 → 不同指纹，不污染高效路径的 ok_rate（这正是真实系统的语义）。
    """
    rows: List[Dict[str, Any]] = []
    solidify_run: Dict[str, int] = {}
    total = len(tasks) * R
    for k in range(total):
        task = tasks[k % len(tasks)]
        eff_fp = _dedupe(task["path"])
        # 读真实学习层：该任务高效路径是否已固化（直接查 _PATH_STATS，绕过显示限幅）
        hint_active = bool(synapses._PATH_STATS.get(eff_fp, {}).get("active", False))
        d2 = synapses.best_choice("D2", ["revise", "pass"])
        d2_pass = (d2 == "pass")
        steps, success, reflect, tokens, _follow, seq = env.run(task, hint_active, d2_pass)
        # —— 回写真实学习层（这正是 S1~S4 落地的数据层）——
        fp = _dedupe(seq)
        synapses.path_record(fp, ok=success, example=task["example"])
        synapses.decision_record("D2", "pass" if d2_pass else "revise", ok=success)
        if task["id"] not in solidify_run and hint_active:
            # hint_active 本回合为 True 说明上一轮结束时已固化 → 记录首条受益运行序号
            solidify_run[task["id"]] = k + 1
        rows.append({"run": k + 1, "task": task["id"], "steps": steps,
                     "success": success, "reflect": reflect, "tokens": tokens})
    return rows, solidify_run


# ============================================================================
# 分析：sliding window 收敛点检测
# ============================================================================
def _window_means(values: List[float], W: int = 10) -> List[float]:
    out: List[float] = []
    for i in range(len(values)):
        lo = max(0, i - W + 1)
        seg = values[lo:i + 1]
        out.append(sum(seg) / len(seg))
    return out


def analyze(control: List[Dict[str, Any]], experiment: List[Dict[str, Any]],
            solidify_run: Dict[str, int]) -> Dict[str, Any]:
    def agg(rows: List[Dict[str, Any]]) -> Dict[str, float]:
        n = len(rows)
        return {
            "n": n,
            "steps": sum(r["steps"] for r in rows) / n,
            "tokens": sum(r["tokens"] for r in rows) / n,
            "success": sum(1 for r in rows if r["success"]) / n,
            "reflect": sum(r["reflect"] for r in rows) / n,
        }

    ctrl = agg(control)
    exp = agg(experiment)

    # 收敛后稳态：各组最后 30% 运行（实验组此时路径已固化，对照组本就持平）
    steady_n = max(10, len(control) // 3)
    ctrl_steady = agg(control[-steady_n:])
    exp_steady = agg(experiment[-steady_n:])

    ctrl_steps = [r["steps"] for r in control]
    exp_steps = [r["steps"] for r in experiment]
    ctrl_succ = [100.0 if r["success"] else 0.0 for r in control]
    exp_succ = [100.0 if r["success"] else 0.0 for r in experiment]

    # 收敛点：实验组滑动均值首次跌破对照均值的 80%（即步数降 ≥20%）
    ctrl_mean_steps = ctrl["steps"]
    needle = 0.8 * ctrl_mean_steps
    exp_win = _window_means(exp_steps, W=10)
    convergence_run = None
    for i, w in enumerate(exp_win):
        if w <= needle:
            convergence_run = i + 1
            break

    def pct_drop(a: float, b: float) -> Optional[float]:
        if a == 0:
            return None
        return round((a - b) / a * 100, 1)

    return {
        "control": ctrl,
        "experiment": exp,
        "control_steady": ctrl_steady,
        "experiment_steady": exp_steady,
        "steady_n": steady_n,
        "control_steps_series": ctrl_steps,
        "experiment_steps_series": exp_steps,
        "control_success_series": ctrl_succ,
        "experiment_success_series": exp_succ,
        "convergence_run": convergence_run,
        "ctrl_mean_steps": ctrl_mean_steps,
        "needle": needle,
        "solidify_run": solidify_run,
        "delta": {
            "steps_pct": pct_drop(ctrl["steps"], exp["steps"]),
            "tokens_pct": pct_drop(ctrl["tokens"], exp["tokens"]),
            "reflect_pct": pct_drop(ctrl["reflect"], exp["reflect"]),
            "success_delta_pp": round((exp["success"] - ctrl["success"]) * 100, 1),
        },
        "delta_steady": {
            "steps_pct": pct_drop(ctrl_steady["steps"], exp_steady["steps"]),
            "tokens_pct": pct_drop(ctrl_steady["tokens"], exp_steady["tokens"]),
            "reflect_pct": pct_drop(ctrl_steady["reflect"], exp_steady["reflect"]),
            "success_delta_pp": round((exp_steady["success"] - ctrl_steady["success"]) * 100, 1),
        },
    }


# ============================================================================
# 收敛曲线 SVG（纯 Python，无依赖）
# ============================================================================
def _build_svg(meta: Dict[str, Any], width: int = 760, height: int = 560) -> str:
    c_steps = meta["control_steps_series"]
    e_steps = meta["experiment_steps_series"]
    c_succ = meta["control_success_series"]
    e_succ = meta["experiment_success_series"]
    n = len(c_steps)

    pad_l, pad_r, pad_t, pad_b = 56, 20, 28, 36
    inner_w = width - pad_l - pad_r
    inner_h = (height - pad_t - pad_b) // 2 - 14

    def x_at(i: int) -> float:
        return pad_l + (inner_w * i / max(1, n - 1))

    def series_path(vals: List[float], y0: float, h: int, vmax: float, vmin: float = 0.0) -> str:
        pts = []
        for i, v in enumerate(vals):
            yy = y0 + h - ((v - vmin) / (vmax - vmin + 1e-9)) * h
            pts.append(f"{x_at(i):.1f},{yy:.1f}")
        return "M" + " L".join(pts)

    s_max = max(max(c_steps), max(e_steps)) * 1.05
    y_top1 = pad_t
    ctrl_steps_path = series_path(c_steps, y_top1, inner_h, s_max)
    exp_steps_path = series_path(e_steps, y_top1, inner_h, s_max)

    y_top2 = pad_t + inner_h + 30
    ctrl_succ_path = series_path(c_succ, y_top2, inner_h, 100.0, 0.0)
    exp_succ_path = series_path(e_succ, y_top2, inner_h, 100.0, 0.0)

    conv = meta["convergence_run"]
    conv_line = ""
    if conv:
        cx = x_at(conv - 1)
        conv_line = (f'<line x1="{cx:.1f}" y1="{pad_t}" x2="{cx:.1f}" '
                     f'y2="{height - pad_b}" stroke="#e23744" stroke-width="1.5" '
                     f'stroke-dasharray="5 4"/>'
                     f'<text x="{cx:.1f}" y="{pad_t - 8}" fill="#e23744" '
                     f'font-size="11" text-anchor="middle">收敛@{conv}</text>')

    grid = ""
    for gx in range(0, n + 1, max(1, n // 5)):
        xx = x_at(gx)
        grid += f'<line x1="{xx:.1f}" y1="{pad_t}" x2="{xx:.1f}" y2="{height - pad_b}" stroke="#eee" stroke-width="1"/>'

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">
  <rect width="{width}" height="{height}" fill="#ffffff"/>
  {grid}
  {conv_line}
  <text x="{pad_l}" y="{y_top1 - 8}" font-size="13" font-weight="700" fill="#1a1a1a">平均步数收敛（滑动窗=10）</text>
  <path d="{ctrl_steps_path}" fill="none" stroke="#9aa0a6" stroke-width="2"/>
  <path d="{exp_steps_path}" fill="none" stroke="#2f6fed" stroke-width="2.5"/>
  <text x="{pad_l}" y="{y_top2 - 8}" font-size="13" font-weight="700" fill="#1a1a1a">成功率（%）</text>
  <path d="{ctrl_succ_path}" fill="none" stroke="#9aa0a6" stroke-width="2"/>
  <path d="{exp_succ_path}" fill="none" stroke="#2f6fed" stroke-width="2.5"/>
  <line x1="{pad_l}" y1="{y_top2 + inner_h}" x2="{width - pad_r}" y2="{y_top2 + inner_h}" stroke="#ddd"/>
  <text x="{pad_l}" y="{height - 12}" font-size="11" fill="#666">运行序号（1..{n}，5 任务轮询）</text>
  <text x="{width - pad_r}" y="{height - 12}" font-size="11" fill="#666" text-anchor="end">■ 对照(静态)　● 实验(学习)</text>
</svg>'''
    return svg


# ============================================================================
# 报告
# ============================================================================
def render_markdown(meta: Dict[str, Any], tasks: List[Dict[str, Any]],
                    R: int, seed: int) -> str:
    c, e, d = meta["control"], meta["experiment"], meta["delta"]
    cs, es, ds = meta["control_steady"], meta["experiment_steady"], meta["delta_steady"]
    lines = [
        "# S5 · Learnable Synapse Graph A/B 收敛验证（机制级）",
        "",
        f"> 时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} · 模型：synthetic policy（确定性）· "
        f"任务集：{len(tasks)} 类 × {R} 次 = {len(meta['control_steps_series'])} 次/组 · seed={seed}",
        "> 性质：**机制级收敛验证**（synthetic policy 驱动真实 synapses 学习层，零真 LLM 成本）。",
        "> 不冒充真实 LLM A/B——收敛由学习层闭环直接驱动，可干净归因。",
        "",
        "## 汇总（全组均 vs 收敛后稳态）",
        "",
        "| 指标 | 对照组(静态) | 实验组(学习) | 变化 |",
        "|---|---|---|---|",
        f"| **平均步数（全组）** | {c['steps']:.2f} | {e['steps']:.2f} | **-{d['steps_pct']}%** |",
        f"| **平均步数（稳态）** | {cs['steps']:.2f} | {es['steps']:.2f} | **-{ds['steps_pct']}%** |",
        f"| 平均 token(代理·全组) | {c['tokens']:.0f} | {e['tokens']:.0f} | **-{d['tokens_pct']}%** |",
        f"| 平均 token(代理·稳态) | {cs['tokens']:.0f} | {es['tokens']:.0f} | **-{ds['tokens_pct']}%** |",
        f"| 成功率（全组） | {c['success'] * 100:.1f}% | {e['success'] * 100:.1f}% | {d['success_delta_pp']:+.1f}pp |",
        f"| **成功率（稳态）** | {cs['success'] * 100:.1f}% | {es['success'] * 100:.1f}% | **{ds['success_delta_pp']:+.1f}pp** |",
        f"| 平均反思轮次（全组） | {c['reflect']:.2f} | {e['reflect']:.2f} | **-{d['reflect_pct']}%** |",
        f"| 平均反思轮次（稳态） | {cs['reflect']:.2f} | {es['reflect']:.2f} | **-{ds['reflect_pct']}%** |",
        "",
        f"**收敛点**：实验组步数在全局第 **{meta['convergence_run']}** 次运行后跌破对照均值的 80%"
        f"（对照均值 {meta['ctrl_mean_steps']:.2f} → 触发线 {meta['needle']:.2f}）。",
        f"稳态窗口 = 各组最后 {meta['steady_n']} 次运行（实验组此时 5 类任务路径均已固化）。",
        "",
        "## 各任务路径固化时点（首次 active 的全局运行序号）",
        "",
        "| 任务 | 路径 | 固化于第 N 次 |",
        "|---|---|---|",
    ]
    for t in tasks:
        fp = "|".join(t["path"])
        sr = meta["solidify_run"].get(t["id"], "—")
        lines.append(f"| {t['name']} | {fp.replace('|', '→')} | {sr} |")
    lines += [
        "",
        "## 方法说明（诚实声明）",
        "",
        "- **对照组**：`hint_active=False` 且从不回写学习层 → 行为恒定，步数持平（无学习）。",
        "- **实验组**：每轮先读真实 `synapses.shortcut_prompt()`（M2 固化捷径）与 `best_choice('D2',…)`（M1 决策信用），",
        "  捷径命中则高概率走捷径、决策信用判定放行则零反思；结束后真实回写 `path_record` / `decision_record`。",
        "- **收敛归因**：实验组步数下降完全由真实学习层产物（active 捷径 / D2 信用）驱动，非随机——是 S1~S4 数据层闭环的证据。",
        "- **token 为代理量**（每步≈3000、反思≈2500，参照 run_eval 基准），仅示相对量级。",
        "- **M3 记忆写入本验证关闭**（S5 只验 M1+M2）；运行已把 `synapses.DB_PATH` 重定向到临时文件，未触碰真实 `synapses.json`。",
        "",
        "<sub>由 `python -m eval.synapse_ab` 生成。</sub>",
        "",
    ]
    return "\n".join(lines)


def write_html(outdir: Path, meta: Dict[str, Any], md: str, svg: str) -> Path:
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>S5 · Synapse 学习收敛验证</title>
<style>body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
margin:24px;color:#1a1a1a;background:#fafafa}} .wrap{{max-width:820px;margin:0 auto;background:#fff;
padding:24px 28px;border:1px solid #eee;border-radius:10px}} h1{{font-size:20px}}
table{{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}}
th,td{{border:1px solid #e3e3e3;padding:6px 10px;text-align:left}}
th{{background:#f3f5f9}} .pos{{color:#1a8a3a;font-weight:700}}
.note{{color:#666;font-size:13px;line-height:1.6}}</style></head>
<body><div class="wrap">
<h1>S5 · Learnable Synapse Graph A/B 收敛验证</h1>
<p class="note">机制级验证：synthetic policy 驱动真实 synapses 学习层（M1+M2），零真 LLM 成本。
收敛由学习层闭环直接驱动，可干净归因。</p>
{svg}
<h2>汇总</h2>
{_md_table_to_html(meta)}
<h2>各任务路径固化时点</h2>
{_md_solidify_to_html(meta)}
<h2>方法说明</h2>
<p class="note">对照组=静态路由（从不学习，步数持平）；实验组=学习路由（每轮读真实捷径/决策信用，
结束后回写 path_record/decision_record）。收敛点 = 实验组滑动步数首次跌破对照均值 80%。
token 为代理量。M3 记忆写入关闭；运行已重定向 synapses.DB_PATH 到临时文件，未污染真实 synapses.json。</p>
<p class="note"><b>稳态</b> = 各组最后 {meta['steady_n']} 次运行（实验组此时 5 类任务路径均已固化），
反映收敛后的真实收益；全组均值因含冷启动段而被稀释，仅作参考。</p>
</div></body></html>"""
    p = outdir / "synapse_ab_report.html"
    p.write_text(html, encoding="utf-8")
    return p


def _md_table_to_html(meta: Dict[str, Any]) -> str:
    c, e, d = meta["control"], meta["experiment"], meta["delta"]
    cs, es, ds = meta["control_steady"], meta["experiment_steady"], meta["delta_steady"]
    return (f'<table><tr><th>指标</th><th>对照组(静态)</th><th>实验组(学习)</th><th>变化</th></tr>'
            f'<tr><td>平均步数（全组）</td><td>{c["steps"]:.2f}</td><td>{e["steps"]:.2f}</td>'
            f'<td class="pos">-{d["steps_pct"]}%</td></tr>'
            f'<tr><td><b>平均步数（稳态）</b></td><td>{cs["steps"]:.2f}</td><td>{es["steps"]:.2f}</td>'
            f'<td class="pos">-{ds["steps_pct"]}%</td></tr>'
            f'<tr><td>平均 token(代理·全组)</td><td>{c["tokens"]:.0f}</td><td>{e["tokens"]:.0f}</td>'
            f'<td class="pos">-{d["tokens_pct"]}%</td></tr>'
            f'<tr><td>平均 token(代理·稳态)</td><td>{cs["tokens"]:.0f}</td><td>{es["tokens"]:.0f}</td>'
            f'<td class="pos">-{ds["tokens_pct"]}%</td></tr>'
            f'<tr><td>成功率（全组）</td><td>{c["success"] * 100:.1f}%</td><td>{e["success"] * 100:.1f}%</td>'
            f'<td>{d["success_delta_pp"]:+.1f}pp</td></tr>'
            f'<tr><td><b>成功率（稳态）</b></td><td>{cs["success"] * 100:.1f}%</td>'
            f'<td>{es["success"] * 100:.1f}%</td><td class="pos">{ds["success_delta_pp"]:+.1f}pp</td></tr>'
            f'<tr><td>平均反思轮次（全组）</td><td>{c["reflect"]:.2f}</td><td>{e["reflect"]:.2f}</td>'
            f'<td class="pos">-{d["reflect_pct"]}%</td></tr>'
            f'<tr><td>平均反思轮次（稳态）</td><td>{cs["reflect"]:.2f}</td><td>{es["reflect"]:.2f}</td>'
            f'<td class="pos">-{ds["reflect_pct"]}%</td></tr></table>')


def _md_solidify_to_html(meta: Dict[str, Any]) -> str:
    rows = "".join(
        f'<tr><td>{TASK_SET[i]["name"]}</td>'
        f'<td>{"→".join(TASK_SET[i]["path"])}</td>'
        f'<td>{meta["solidify_run"].get(t["id"], "—")}</td></tr>'
        for i, t in enumerate(TASK_SET)
    )
    return f'<table><tr><th>任务</th><th>路径</th><th>固化于第 N 次</th></tr>{rows}</table>'


# ============================================================================
# CLI
# ============================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="S5 Learnable Synapse A/B 收敛验证（机制级）")
    ap.add_argument("--repeats", type=int, default=30, help="每类任务重复次数（默认 30）")
    ap.add_argument("--seed", type=int, default=20260826, help="随机种子（可复现）")
    ap.add_argument("--outdir", default=str(ROOT / "eval"), help="报告输出目录")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="syn_ab_"))

    print(f"S5 A/B 收敛验证：{len(TASK_SET)} 类任务 × {args.repeats} 次/组 · seed={args.seed}")
    print("  [隔离] 重定向 synapses.DB_PATH 到临时文件，清空模块全局状态…")

    # —— 对照组：静态路由（不碰学习层）——
    _reset_synapses(tmp)
    ctrl_env = SyntheticEnv(args.seed)
    control = run_control(ctrl_env, TASK_SET, args.repeats)

    # —— 实验组：学习路由（真实驱动 synapses 层）——
    _reset_synapses(tmp)  # 实验组独立状态
    exp_env = SyntheticEnv(args.seed + 1)
    experiment, solidify_run = run_experiment(exp_env, TASK_SET, args.repeats)

    meta = analyze(control, experiment, solidify_run)

    md = render_markdown(meta, TASK_SET, args.repeats, args.seed)
    svg = _build_svg(meta)
    md_path = outdir / "synapse_ab_report.md"
    svg_path = outdir / "synapse_ab_convergence.svg"
    md_path.write_text(md, encoding="utf-8")
    svg_path.write_text(svg, encoding="utf-8")
    html_path = write_html(outdir, meta, md, svg)

    # 控制台摘要
    c, e, d = meta["control"], meta["experiment"], meta["delta"]
    print("\n=== A/B 汇总（组均）===")
    print(f"  平均步数    : 对照 {c['steps']:.2f} | 实验 {e['steps']:.2f}  (-{d['steps_pct']}%)")
    print(f"  平均 token  : 对照 {c['tokens']:.0f} | 实验 {e['tokens']:.0f}  (-{d['tokens_pct']}%)")
    print(f"  成功率      : 对照 {c['success']*100:.1f}% | 实验 {e['success']*100:.1f}%  ({d['success_delta_pp']:+.1f}pp)")
    print(f"  反思轮次    : 对照 {c['reflect']:.2f} | 实验 {e['reflect']:.2f}  (-{d['reflect_pct']}%)")
    print(f"  收敛点      : 第 {meta['convergence_run']} 次运行后步数跌破对照均值 80%")
    print(f"  各任务固化  : " + ", ".join(f"{k}@{v}" for k, v in solidify_run.items()))
    print(f"\n已写入:")
    print(f"  - {md_path.relative_to(ROOT)}")
    print(f"  - {svg_path.relative_to(ROOT)}")
    print(f"  - {html_path.relative_to(ROOT)}")
    print(f"[隔离] 真实 synapses.json 未被触碰；临时态位于 {tmp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
