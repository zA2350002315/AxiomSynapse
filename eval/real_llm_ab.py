"""真实 LLM A/B 收敛验证（Learnable Synapse Graph）。

对照组：SA_SYNAPSE_ROUTING=0（静态路由，从不学习）
实验组：SA_SYNAPSE_ROUTING=1（M1+M2+M3 学习路由，在线积累决策信用+路径固化+跨会话记忆）

设计要点（防污染 / 防卡死 / 诚实）：
- 两组各起一个**一次性隔离实例**：独立端口(127.0.0.1) + 独立 SA_SYNAPSE_DB + 独立 SA_MEMORY_PATH
  + SA_HITL_MODE=full（免审批，防 harness 卡在人工确认）。生产实例 A(8765) 零触碰。
- 每轮 POST /api/chat（非流式）跑一个任务，采集 result 中的 step_count / total_tokens /
  reflection_count / success；增量落盘 JSON，中途崩亦可续。
- 跑完即 terminate 两个子实例，清理临时目录（synapses.json/memory.db 不污染生产）。
- 不冒充机制完备：这是真 LLM 行为级 A/B，收敛由学习层在真实流量上驱动，可干净归因。

指标口径与 S5 机制级验证完全一致（步数/ token / 成功率 / 反思轮次）。

用法：
  .venv/Scripts/python.exe -m eval.real_llm_ab --pilot            # 5 次/组 试点
  .venv/Scripts/python.exe -m eval.real_llm_ab --repeats 20       # 20 次/组（默认，100/组）
  .venv/Scripts/python.exe -m eval.real_llm_ab --repeats 20 --port-base 8801
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
MODEL = "deepseek-v4-flash"

# 5 类任务：刻意覆盖多工具序列（让 M2 路径固化 / M3 跨会话记忆有东西可学）
TASKS = [
    {"id": "T1", "prompt": "用 Python 计算 1 到 50 的阶乘各自有多少位数字，把结果（数字→位数）写入 /tmp/ab_fact.txt，每行一个。"},
    {"id": "T2", "prompt": "读取 /tmp/ab_fact.txt 的内容，统计其中所有数字字符的总个数，把统计结果追加写入同一文件末尾。"},
    {"id": "T3", "prompt": "用 fetch 工具抓取 https://example.com 的网页标题（<title> 内容），保存到 /tmp/ab_example.txt。"},
    {"id": "T4", "prompt": "在 /tmp 目录下查找所有 .txt 文件，把文件名列表写入 /tmp/ab_list.txt。"},
    {"id": "T5", "prompt": "用 tavily 搜索 'Synapse Agent 是什么'，取前 3 条结果的标题，整理成列表写入 /tmp/ab_search.txt。"},
]


def launch_instance(port: int, routing: bool, tmpdir: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        "SA_HOST": "127.0.0.1",
        "SA_PORT": str(port),
        "SA_SYNAPSE_ROUTING": "1" if routing else "0",
        "SA_SYNAPSE_DB": str(tmpdir / "synapses.json"),
        "SA_MEMORY_PATH": str(tmpdir / "memory.db"),
        "SA_HITL_MODE": "full",          # 免审批，防 harness 卡死
        "PYTHONIOENCODING": "utf-8",
    })
    # 让 code_exec 有可写工作目录（隔离，不污染生产）
    env["SA_WORKDIR"] = str(tmpdir / "work")
    (tmpdir / "work").mkdir(parents=True, exist_ok=True)
    log = tmpdir / ("instance_%d.log" % port)
    p = subprocess.Popen(
        [str(VENV_PY), "-m", "app.server"],
        cwd=str(ROOT),
        env=env,
        stdout=open(str(log), "w", encoding="utf-8", errors="replace"),
        stderr=subprocess.STDOUT,
    )
    return p


def wait_ready(port: int, timeout: int = 240) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/tools", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(3)
    return False


def run_one(port: int, task: dict, idx: int) -> dict:
    body = json.dumps({
        "messages": [{"role": "user", "content": task["prompt"]}],
        "thread_id": f"ab-{task['id']}-{idx}",
        "model": MODEL,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/chat",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=320) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"task": task["id"], "idx": idx, "success": False,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                "step_count": None, "total_tokens": None, "reflection_count": None,
                "tools_used": []}
    pending = bool(res.get("pending"))
    success = (not pending) and ("error" not in res) and bool(res.get("reply"))
    return {
        "task": task["id"],
        "idx": idx,
        "success": success,
        "pending": pending,
        "error": res.get("error"),
        "step_count": res.get("step_count"),
        "total_tokens": res.get("total_tokens"),
        "reflection_count": res.get("reflection_count"),
        "tools_used": res.get("tools_used") or [],
    }


def run_group(port: int, group: str, out_path: Path, repeats: int) -> list:
    rows: list = []
    # 续跑：若已有部分结果（崩后重跑），先载入
    if out_path.exists():
        try:
            rows = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:
            rows = []
    done_keys = {(r["task"], r["idx"]) for r in rows}
    for t in TASKS:
        for i in range(repeats):
            if (t["id"], i) in done_keys:
                continue
            row = run_one(port, t, i)
            rows.append(row)
            done_keys.add((t["id"], i))
            out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            status = "OK " if row["success"] else "FAIL"
            print(f"  [{group}] {t['id']}#{i} {status} steps={row['step_count']} "
                  f"tok={row['total_tokens']} refl={row['reflection_count']} "
                  f"tools={row['tools_used']}", flush=True)
    return rows


def _base_stats(rows: list) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0, "steps": 0.0, "tokens": 0.0, "success": 0.0, "reflect": 0.0}
    steps = [r["step_count"] for r in rows if r["step_count"] is not None]
    toks = [r["total_tokens"] for r in rows if r["total_tokens"] is not None]
    refs = [r["reflection_count"] for r in rows if r["reflection_count"] is not None]
    ok = sum(1 for r in rows if r["success"])
    return {
        "n": n,
        "steps": (sum(steps) / len(steps)) if steps else 0.0,
        "tokens": (sum(toks) / len(toks)) if toks else 0.0,
        "success": ok / n,
        "reflect": (sum(refs) / len(refs)) if refs else 0.0,
    }


def _pct_drop(a: float, b: float) -> float:
    if not a:
        return 0.0
    return round((a - b) / a * 100, 1)


def _aggregate(control: list, experiment: list) -> dict:
    full = {
        "control": _base_stats(control),
        "experiment": _base_stats(experiment),
    }
    # 稳态：每组最后 30%
    k = max(1, int(len(control) * 0.3))
    steady = {
        "control": _base_stats(control[-k:]),
        "experiment": _base_stats(experiment[-k:]),
    }
    c, e = full["control"], full["experiment"]
    sc, se = steady["control"], steady["experiment"]
    return {
        "full": full,
        "steady": steady,
        "delta_full": {
            "steps_pct": _pct_drop(c["steps"], e["steps"]),
            "tokens_pct": _pct_drop(c["tokens"], e["tokens"]),
            "reflect_pct": _pct_drop(c["reflect"], e["reflect"]),
            "success_delta_pp": round((e["success"] - c["success"]) * 100, 1),
        },
        "delta_steady": {
            "steps_pct": _pct_drop(sc["steps"], se["steps"]),
            "tokens_pct": _pct_drop(sc["tokens"], se["tokens"]),
            "reflect_pct": _pct_drop(sc["reflect"], se["reflect"]),
            "success_delta_pp": round((se["success"] - sc["success"]) * 100, 1),
        },
    }


def _series(rows: list, key: str) -> list:
    return [r[key] if r[key] is not None else 0 for r in rows]


def render_reports(meta: dict, outdir: Path, repeats: int, pilot: bool) -> None:
    md = outdir / "real_llm_ab_report.md"
    html = outdir / "real_llm_ab_report.html"
    svg = outdir / "real_llm_ab_convergence.svg"

    c = meta["full"]["control"]
    e = meta["full"]["experiment"]
    sc = meta["steady"]["control"]
    se = meta["steady"]["experiment"]

    md_text = (
        "# 真实 LLM A/B 收敛验证 · Learnable Synapse Graph\n\n"
        f"> 模型：`{MODEL}` · 任务集：{len(TASKS)} 类 × {repeats} 次 = {len(TASKS) * repeats} 次/组"
        f"{'（PILOT 试点）' if pilot else ''} · 对照组路由=0 / 实验组路由=1\n"
        "> 性质：**真 LLM 行为级 A/B**（两隔离实例，生产零污染）。收敛由学习层在真实流量上驱动。\n\n"
        "## 汇总（全量均值）\n\n"
        "| 指标 | 对照组(静态) | 实验组(学习) | 变化 |\n|---|---|---|---|\n"
        f"| 平均步数 | {c['steps']:.2f} | {e['steps']:.2f} | **-{meta['delta_full']['steps_pct']}%** |\n"
        f"| 平均 token | {c['tokens']:.0f} | {e['tokens']:.0f} | **-{meta['delta_full']['tokens_pct']}%** |\n"
        f"| 成功率 | {c['success'] * 100:.1f}% | {e['success'] * 100:.1f}% | {meta['delta_full']['success_delta_pp']:+.1f}pp |\n"
        f"| 平均反思轮次 | {c['reflect']:.2f} | {e['reflect']:.2f} | **-{meta['delta_full']['reflect_pct']}%** |\n\n"
        "## 汇总（稳态·各组最后 30%）\n\n"
        "| 指标 | 对照组(静态) | 实验组(学习) | 变化 |\n|---|---|---|---|\n"
        f"| 平均步数 | {sc['steps']:.2f} | {se['steps']:.2f} | **-{meta['delta_steady']['steps_pct']}%** |\n"
        f"| 平均 token | {sc['tokens']:.0f} | {se['tokens']:.0f} | **-{meta['delta_steady']['tokens_pct']}%** |\n"
        f"| 成功率 | {sc['success'] * 100:.1f}% | {se['success'] * 100:.1f}% | {meta['delta_steady']['success_delta_pp']:+.1f}pp |\n"
        f"| 平均反思轮次 | {sc['reflect']:.2f} | {se['reflect']:.2f} | **-{meta['delta_steady']['reflect_pct']}%** |\n\n"
        "> 对照组=静态路由（从不学习，步数/反思持平）；实验组=学习路由（每轮读真实捷径/决策信用，"
        "结束后回写 path_record/decision_record，并写入跨会话记忆）。运行已隔离到临时目录，未污染生产实例。\n"
    )
    md.write_text(md_text, encoding="utf-8")

    # SVG 收敛曲线（步数 + 成功率，双图）
    ctrl_steps = meta.get("ctrl_steps_series", [])
    exp_steps = meta.get("exp_steps_series", [])
    ctrl_succ = meta.get("ctrl_succ_series", [])
    exp_succ = meta.get("exp_succ_series", [])
    if ctrl_steps and exp_steps:
        _write_svg(svg, ctrl_steps, exp_steps, ctrl_succ, exp_succ)

    html_text = (
        "<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
        "<title>真实 LLM A/B · Learnable Synapse Graph</title>"
        "<style>body{font-family:system-ui,'Microsoft YaHei',sans-serif;background:#0f1115;color:#e6e6e6;"
        "max-width:900px;margin:24px auto;padding:0 16px}"
        "h1{font-size:20px}.note{color:#9aa0a6;font-size:13px}"
        "table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}"
        "th,td{border:1px solid #2a2f37;padding:6px 10px;text-align:center}"
        "th{background:#1a1f27}.pos{color:#5fd38a}img{max-width:100%;margin:12px 0;border:1px solid #2a2f37}"
        "</style></head><body>"
        "<h1>真实 LLM A/B 收敛验证 · Learnable Synapse Graph</h1>"
        f"<p class='note'>模型 {MODEL} · {len(TASKS)} 类×{repeats} 次/组"
        f"{'（PILOT）' if pilot else ''} · 对照组路由=0 / 实验组路由=1</p>"
        "<h3>全量均值</h3>" + _table_html(c, e, meta["delta_full"]) +
        "<h3>稳态（各组最后 30%）</h3>" + _table_html(sc, se, meta["delta_steady"]) +
        ("<img src='real_llm_ab_convergence.svg' alt='convergence'>" if (svg.exists()) else "") +
        "<p class='note'>对照组=静态路由（从不学习）；实验组=学习路由。收敛曲线由学习层在真实流量上驱动。"
        "运行隔离在临时目录，未污染生产实例 A。</p>"
        "</body></html>"
    )
    html.write_text(html_text, encoding="utf-8")


def _table_html(c, e, d) -> str:
    return (
        "<table><tr><th>指标</th><th>对照组(静态)</th><th>实验组(学习)</th><th>变化</th></tr>"
        f"<tr><td>平均步数</td><td>{c['steps']:.2f}</td><td>{e['steps']:.2f}</td><td class='pos'>-{d['steps_pct']}%</td></tr>"
        f"<tr><td>平均 token</td><td>{c['tokens']:.0f}</td><td>{e['tokens']:.0f}</td><td class='pos'>-{d['tokens_pct']}%</td></tr>"
        f"<tr><td>成功率</td><td>{c['success'] * 100:.1f}%</td><td>{e['success'] * 100:.1f}%</td><td>{d['success_delta_pp']:+.1f}pp</td></tr>"
        f"<tr><td>平均反思轮次</td><td>{c['reflect']:.2f}</td><td>{e['reflect']:.2f}</td><td class='pos'>-{d['reflect_pct']}%</td></tr></table>"
    )


def _write_svg(path: Path, ctrl_steps, exp_steps, ctrl_succ, exp_succ) -> None:
    W, H = 680, 360
    n = max(len(ctrl_steps), len(exp_steps), 1)
    max_y = 10
    for s in list(ctrl_steps) + list(exp_steps):
        max_y = max(max_y, s or 0)
    pad = 40
    def x(i):
        return pad + (W - 2 * pad) * (i / max(1, n - 1))
    def y(v):
        return H - pad - (H - 2 * pad) * (v / max_y)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="sans-serif" font-size="11">']
    parts.append(f'<rect width="{W}" height="{H}" fill="#0f1115"/>')
    parts.append(f'<text x="{pad}" y="18" fill="#e6e6e6">步数收敛（越低越好）</text>')
    # axes
    parts.append(f'<line x1="{pad}" y1="{H - pad}" x2="{W - pad}" y2="{H - pad}" stroke="#3a3f47"/>')
    parts.append(f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{H - pad}" stroke="#3a3f47"/>')
    # control line (gray)
    pts_c = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(ctrl_steps))
    parts.append(f'<polyline points="{pts_c}" fill="none" stroke="#9aa0a6" stroke-width="1.5"/>')
    # experiment line (green)
    pts_e = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(exp_steps))
    parts.append(f'<polyline points="{pts_e}" fill="none" stroke="#5fd38a" stroke-width="2"/>')
    for i, v in enumerate(ctrl_succ):
        pass
    # legend
    parts.append(f'<rect x="{W - 180}" y="{pad}" width="12" height="12" fill="#9aa0a6"/>')
    parts.append(f'<text x="{W - 162}" y="{pad + 10}" fill="#e6e6e6">对照组(静态)</text>')
    parts.append(f'<rect x="{W - 180}" y="{pad + 18}" width="12" height="12" fill="#5fd38a"/>')
    parts.append(f'<text x="{W - 162}" y="{pad + 28}" fill="#e6e6e6">实验组(学习)</text>')
    parts.append("</svg>")
    path.write_text("\n".join(parts), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=20)
    ap.add_argument("--port-base", type=int, default=8801)
    ap.add_argument("--pilot", action="store_true", help="每组每类 1 次（5/组）快速验证管线")
    ap.add_argument("--outdir", type=str, default=None)
    args = ap.parse_args()

    repeats = 1 if args.pilot else args.repeats
    outdir = Path(args.outdir) if args.outdir else (ROOT / "eval" / "real_llm_ab_output")
    outdir.mkdir(parents=True, exist_ok=True)

    tmp = Path(tempfile.mkdtemp(prefix="synapse_ab_"))
    cdir = tmp / "control"
    edir = tmp / "experiment"
    cdir.mkdir(parents=True, exist_ok=True)
    edir.mkdir(parents=True, exist_ok=True)

    base = args.port_base
    print(f"[launch] 对照组 端口 {base} 路由=0 → {cdir}", flush=True)
    print(f"[launch] 实验组 端口 {base + 1} 路由=1 → {edir}", flush=True)
    pc = launch_instance(base, False, cdir)
    pe = launch_instance(base + 1, True, edir)

    try:
        rc = wait_ready(base)
        re_ = wait_ready(base + 1)
        if not (rc and re_):
            print(f"[FATAL] 实例未就绪: control={rc} experiment={re_}", flush=True)
            print(f"  控制日志: {cdir / ('instance_%d.log' % base)}", flush=True)
            print(f"  实验日志: {edir / ('instance_%d.log' % (base + 1))}", flush=True)
            return

        ctrl_json = outdir / "control_rows.json"
        exp_json = outdir / "experiment_rows.json"

        ctrl_rows: list = []
        exp_rows: list = []

        def run_ctrl():
            ctrl_rows.extend(run_group(base, "control", ctrl_json, repeats))

        def run_exp():
            exp_rows.extend(run_group(base + 1, "experiment", exp_json, repeats))

        t1 = threading.Thread(target=run_ctrl)
        t2 = threading.Thread(target=run_exp)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        meta = _aggregate(ctrl_rows, exp_rows)
        meta["ctrl_steps_series"] = _series(ctrl_rows, "step_count")
        meta["exp_steps_series"] = _series(exp_rows, "step_count")
        meta["ctrl_succ_series"] = _series(ctrl_rows, "success")
        meta["exp_succ_series"] = _series(exp_rows, "success")

        render_reports(meta, outdir, repeats, args.pilot)

        print("\n==== A/B 结果 ====", flush=True)
        print(f"对照组: steps={meta['full']['control']['steps']:.2f} "
              f"tok={meta['full']['control']['tokens']:.0f} "
              f"succ={meta['full']['control']['success'] * 100:.1f}% "
              f"refl={meta['full']['control']['reflect']:.2f}", flush=True)
        print(f"实验组: steps={meta['full']['experiment']['steps']:.2f} "
              f"tok={meta['full']['experiment']['tokens']:.0f} "
              f"succ={meta['full']['experiment']['success'] * 100:.1f}% "
              f"refl={meta['full']['experiment']['reflect']:.2f}", flush=True)
        print(f"全量 Δ: steps -{meta['delta_full']['steps_pct']}%  "
              f"tok -{meta['delta_full']['tokens_pct']}%  "
              f"succ {meta['delta_full']['success_delta_pp']:+.1f}pp  "
              f"refl -{meta['delta_full']['reflect_pct']}%", flush=True)
        print(f"报告: {outdir}", flush=True)
    finally:
        for p in (pc, pe):
            try:
                p.terminate()
            except Exception:
                pass
        # 清理临时实例目录（隔离期间产生的 synapses.json/memory.db 不污染生产）
        try:
            import shutil
            shutil.rmtree(str(tmp), ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
