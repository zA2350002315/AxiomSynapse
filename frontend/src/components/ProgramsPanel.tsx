import { useCallback, useEffect, useState } from "react";
import { fetchPrograms, programPost } from "../lib/api";
import type { AbBenchState, AmortizeCurve, ProgramDetail, ProgramSummary, RunProbeResult } from "../types";
import { Badge, Button, Empty, Skeleton, Switch } from "./ui";
import Markdown from "./Markdown";
import { Trash2, AlertTriangle } from "../lib/icons";
import ProgramFlowChart from "./program/ProgramFlowChart";
import ProgramEditor from "./program/ProgramEditor";

/* ================= 程序面板（Agent 即编译器的脸面） =================
   程序卡片：版本/验收徽标/触发词 + 摊销曲线（程序 vs loop 累计成本，交叉点标注）。
   A/B 演示台：同任务 loop vs 程序 左右并排（答案/成本/步数/耗时）+ 摊销曲线整图。
   数据：GET /api/program + POST {action: amortize|baseline|run|set_routing}。
   实测（memory-tidy · glm-5.3-flash）：loop 54.4k tok/次·17s vs 程序 ~10k tok/次·8s，交叉第 1 次。 */

function fmtTok(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : String(n);
}

/* ===== A/B 结果持久化 =====
   ProgramsPanel 随右侧视图切换被卸载（TracePanel 条件渲染），ab/curves 全在组件
   内存 state —— 切走/刷新即丢；跑动中切走还会让完成回调的 setAb 因 pid 不匹配被
   静默丢弃（"跑了但图没出来"）。修法：每阶段完成即写 localStorage（写入不依赖
   组件存活），挂载时自动恢复最近一次完成的 A/B 结果。后端 ledger 只存 token 用量
   累计，单次 run 的 reply/步数不落库，故只能前端持久化。 */
const AB_LS_KEY = "synapse.ab.bench.v1";

function saveAb(state: AbBenchState, ver?: number) {
  try {
    localStorage.setItem(AB_LS_KEY, JSON.stringify({ ab: state, ver: ver ?? 1 }));
  } catch { /* LS 满/禁用不影响主流程 */ }
}

function loadAb(): { ab: AbBenchState; ver: number } | null {
  try {
    const raw = localStorage.getItem(AB_LS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { ab: AbBenchState; ver?: number };
    if (!parsed?.ab || typeof parsed.ab.pid !== "string") return null;
    return { ab: parsed.ab, ver: parsed.ver ?? 1 };
  } catch { return null; }
}

const idleAb = (pid = ""): AbBenchState => ({ pid, phase: "idle", loop: null, prog: null, curve: null, loopMs: null, progMs: null, err: undefined });

function CurveSvg({ curve, wide }: { curve: AmortizeCurve; wide?: boolean }) {
  const W = wide ? 640 : 320;
  const H = wide ? 200 : 110;
  const prog = curve.program_cumulative;
  const loop = curve.loop_cumulative;
  if (prog.length < 1 || loop.length < 1) return null;
  const max = Math.max(...prog, ...loop, 1);
  const n = Math.max(prog.length, loop.length);
  const x = (i: number) => (i / Math.max(n - 1, 1)) * (W - 14) + 8;
  const y = (v: number) => H - 14 - (v / max) * (H - 32);
  const path = (arr: number[]) =>
    arr.map((v, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const cross = curve.crossover_run;
  return (
    <svg className="pp-curve" viewBox={`0 0 ${W} ${H}`}>
      <line x1={8} y1={H - 14} x2={W - 6} y2={H - 14} stroke="var(--line)" strokeWidth="1" />
      {cross != null && cross >= 1 && cross <= n && (
        <line
          x1={x(cross - 1)} y1={6} x2={x(cross - 1)} y2={H - 14}
          stroke="var(--pink)" strokeWidth="1" strokeDasharray="3 3" opacity=".55"
        />
      )}
      <path d={path(loop)} fill="none" stroke="var(--txt3,#9c8995)" strokeWidth="1.4" strokeDasharray="4 3" />
      <path d={path(prog)} fill="none" stroke="var(--pink)" strokeWidth={wide ? 2.2 : 1.8} />
      <text x={W - 120} y={wide ? 22 : 14} fontSize={wide ? 13 : 10} fill="var(--txt3,#9c8995)" opacity=".9">
        -- loop 累计
      </text>
      <text x={W - 120} y={wide ? 40 : 28} fontSize={wide ? 13 : 10} fill="var(--pink-text,#b0406a)">
        — 程序累计
      </text>
      {cross != null && cross >= 1 && cross <= n && (
        <text x={6} y={wide ? 22 : 14} fontSize={wide ? 13 : 10} fill="var(--pink-text,#b0406a)">
          ⚡ 交叉点 · 第 {cross} 次{wide ? `（从第 ${cross} 次起程序更省）` : ""}
        </text>
      )}
    </svg>
  );
}

/* ===== A/B 演示台：同任务 loop vs 程序 ===== */

function Metric({ icon, label, value, strong }: { icon: string; label: string; value: string; strong?: boolean }) {
  return (
    <div className="ab-metric">
      <span className="ab-metric-ic">{icon}</span>
      <span className="ab-metric-lb">{label}</span>
      <span className={`ab-metric-v${strong ? " ab-metric-v-strong" : ""}`}>{value}</span>
    </div>
  );
}

function AbSide({ title, tone, res, ms, badge }: {
  title: string;
  tone: "loop" | "prog";
  res: RunProbeResult;
  ms: number | null;
  badge?: string;
}) {
  const toks = res.total_tokens;
  return (
    <div className={`ab-col ab-${tone}`}>
      <div className="ab-col-head">
        <span className="ab-col-title">{title}</span>
        {badge && <span className="ab-badge">{badge}</span>}
      </div>
      <div className="ab-metrics">
        <Metric icon="⏱" label="耗时" value={ms != null ? `${(ms / 1000).toFixed(1)}s` : "—"} />
        <Metric icon="🪜" label="步数" value={String(res.step_count)} />
        <Metric icon="⚡" label="tokens" value={fmtTok(toks)} strong />
        <Metric
          icon="💾"
          label="缓存命中"
          value={res.cache_hit_rate ? `${Math.round((res.cache_hit_rate || 0) * 100)}%` : "—"}
        />
      </div>
      <div className="ab-reply">
        <Markdown text={res.reply} />
      </div>
      {res.tools_used.length > 0 && (
        <div className="ab-tools">
          {res.tools_used.map((t) => (
            <span className="ab-tool" key={t}>🔧 {t}</span>
          ))}
        </div>
      )}
    </div>
  );
}

function AbBench({ ab, ver, onRun, onClose }: {
  ab: AbBenchState;
  ver: number;
  onRun: () => void;
  onClose: () => void;
}) {
  const busy = ab.phase === "baseline" || ab.phase === "run" || ab.phase === "curve";
  const loopTok = ab.loop?.total_tokens ?? 0;
  const progTok = ab.prog?.total_tokens ?? 0;
  const saving = loopTok - progTok;
  const pct = loopTok > 0 ? Math.round((saving / loopTok) * 100) : 0;
  const stage = { baseline: "① loop 基线运行中…", run: "② 编译程序运行中…", curve: "③ 汇总摊销曲线…" }[ab.phase as string] ?? "";
  return (
    <div className="ab-bench">
      <div className="ab-head">
        <span className="ab-title">⚡ A/B 演示台</span>
        <span className="ab-sub">同任务 · loop vs 编译程序 · 每次独立线程（不污染主对话）</span>
        <div className="ab-head-actions">
          <Button size="sm" onClick={onRun} disabled={busy} loading={busy}>重跑 A/B</Button>
          <Button size="sm" variant="ghost" onClick={onClose}>收起</Button>
        </div>
      </div>

      {ab.phase === "error" && <div className="ab-err">运行失败：{ab.err}</div>}

      {busy && (
        <div className="ab-stage">
          <span className="ui-spinner" aria-hidden="true" />
          <span>{stage}（每次完整对比约 25~40s，串行两次真实执行）</span>
        </div>
      )}

      {ab.phase === "done" && ab.loop && ab.prog && (
        <>
          <div className="ab-grid">
            <AbSide title="loop 默认模式" tone="loop" res={ab.loop} ms={ab.loopMs} />
            <div className="ab-vs">
              <span className="ab-vs-txt">VS</span>
              {pct > 0 && <span className="ab-win">程序省 {pct}%</span>}
            </div>
            <AbSide title={`编译程序 v${ver}`} tone="prog" res={ab.prog} ms={ab.progMs} badge={pct > 0 ? `⚡ 省 ${fmtTok(saving)} tok` : undefined} />
          </div>
          <div className="ab-summary">
            单次实测：loop <b>{fmtTok(loopTok)} tok</b> vs 程序 <b>{fmtTok(progTok)} tok</b> ——
            程序每跑一次省 <b className="ab-save">{fmtTok(saving)} tok（{pct}%）</b>，速度{(ab.loopMs && ab.progMs) ? ` ${(ab.loopMs / ab.progMs).toFixed(1)}×` : ""}。
          </div>
        </>
      )}

      {ab.curve && (ab.phase === "done" || ab.phase === "curve") && (
        <div className="ab-curve-zone">
          <div className="ab-curve-title">摊销曲线整图（ledger 实测：loop {ab.curve.recorded_loop_runs} 次 · 程序 {ab.curve.recorded_program_runs} 次）</div>
          <div className="ab-curve-wide">
            <CurveSvg curve={ab.curve} wide />
          </div>
          {ab.curve.baseline_estimated ? (
            <div className="lg-warn"><AlertTriangle size={11} /> 曲线基于程序自身均值估计（无 loop 基线），仅供演示——本台每次运行都会把真分母写进 ledger。</div>
          ) : (
            <div className="ab-curve-note">
              loop 单次均值 <b>{fmtTok(ab.curve.loop_per_run_est)} tok</b> · 程序侧累计 {fmtTok(ab.curve.program_cumulative[ab.curve.program_cumulative.length - 1] ?? 0)} tok ·
              交叉点 <b>第 {ab.curve.crossover_run ?? "—"} 次</b>
              {ab.curve.crossover_run != null && `（compile_cost=0 时程序首跑即回本）`}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* ===== 程序管理抽屉：详情 / 触发词编辑 / 路由开关 / 删除 =====
   操作走 POST /api/program {action: get|update_match|set_enabled|delete}——
   后端 8d2acb6 起注册表支持持久化落盘/删除三清/下线恢复（重启不丢）。 */

function ProgramManage({ p, detail, detailErr, busy, onToggle, onDelete, onClose, onEdit }: {
  p: ProgramSummary;
  detail: ProgramDetail | null;
  detailErr: string;
  busy: boolean;
  onToggle: (enabled: boolean) => void;
  onEdit: (detail: ProgramDetail | null) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const [kw, setKw] = useState(p.match_keywords.join("、"));
  const [rx, setRx] = useState(p.match_regex ?? "");
  const [saving, setSaving] = useState(false);
  const [confirmDel, setConfirmDel] = useState(false);
  const [saveMsg, setSaveMsg] = useState("");

  const saveMatch = async () => {
    const keywords = kw.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean);
    const regex = rx.trim() || null;
    setSaving(true); setSaveMsg("");
    try {
      const res = (await programPost({ action: "update_match", program_id: p.id, keywords, regex })) as {
        ok: boolean; error?: string; match_keywords?: string[]; match_regex?: string | null; saved?: boolean;
      };
      if (!res.ok) { setSaveMsg(`❌ ${res.error ?? "保存失败"}`); return; }
      setSaveMsg(res.saved ? "✅ 已保存并落盘" : "✅ 已保存（落盘失败，仅内存态）");
    } catch (e) { setSaveMsg(`❌ ${String(e)}`); }
    setSaving(false);
  };

  const art = detail?.artifact;
  return (
    <div className="pm-panel">
      <div className="pm-head">
        <span className="pm-title">管理 · {p.id} v{p.version}</span>
        <Button size="sm" variant="ghost" onClick={() => onEdit(detail)} title="在画布中可视化编排此程序">画布编辑</Button>
        <Button size="sm" variant="ghost" onClick={onClose}>收起</Button>
      </div>

      {/* 行 1：路由开关 + 删除（管理态） */}
      <div className="pm-row">
        <div className="pm-toggle">
          <span title="开启 = 命中触发词的请求自动走程序；关闭 = 保留注册，仅 @program 显式直呼">自动路由</span>
          <Switch checked={p.routed} disabled={busy} onChange={(v) => { setConfirmDel(false); onToggle(v); }} />
          <span className="pm-note">{p.routed ? "路由中" : "已下线"}</span>
        </div>
        <div className="pm-del">
          {!confirmDel ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmDel(true)} title="从内存 + DB + 磁盘工件三处彻底删除" icon={<Trash2 size={12} />}>删除程序</Button>
          ) : (
            <>
              <span className="pm-del-warn">确认彻底删除（三清）？</span>
              <Button size="sm" disabled={busy} onClick={onDelete}>确认删除</Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirmDel(false)}>取消</Button>
            </>
          )}
        </div>
      </div>

      {/* 行 2：触发词编辑 */}
      <div className="pm-row pm-edit">
        <div className="pm-field">
          <label className="pm-label">触发词（逗号分隔，任一命中即路由）</label>
          <input
            className="pm-input"
            value={kw}
            onChange={(e) => setKw(e.target.value)}
            placeholder="如：记忆体检、整理周报"
            disabled={busy}
          />
        </div>
        <div className="pm-field">
          <label className="pm-label">正则（可选，优先级高于关键词；清空 = 无）</label>
          <input
            className="pm-input"
            value={rx}
            onChange={(e) => setRx(e.target.value)}
            placeholder="如：每天.*(汇报|体检)"
            disabled={busy}
          />
        </div>
        <div className="pm-edit-actions">
          <Button size="sm" variant="primary" disabled={busy} loading={saving} onClick={() => void saveMatch()}>保存触发词</Button>
          {saveMsg && <span className="pm-save-msg">{saveMsg}</span>}
        </div>
      </div>

      {/* 行 3：结构详情 */}
      <div className="pm-detail">
        {detailErr && <div className="pm-err">详情加载失败：{detailErr}</div>}
        {!detail && !detailErr && <Skeleton rows={2} />}
        {art && (
          <>
            <div className="pm-kv">
              <span className="pm-kv-item">来源 <b>{art.provenance?.compiled_by ?? "?"}{art.provenance?.run_verified ? " · 真跑验证✓" : ""}</b></span>
              <span className="pm-kv-item">节点 <b>{art.nodes.length}</b></span>
              <span className="pm-kv-item">边 <b>{art.edges?.length ?? 0}</b></span>
              <span className="pm-kv-item">验收测试 <b>{art.acceptance?.tests.length ?? 0} 条</b></span>
              <span className="pm-kv-item">落盘 <b>{p.persisted ? "💾 programs/" + p.id + ".json" : "✗ 未落盘（重启将丢失）"}</b></span>
            </div>
            {art.provenance?.source_task && (
              <div className="pm-src-task">📋 任务原文：{art.provenance.source_task}</div>
            )}
            {/* 程序流程图 */}
            <div className="pm-flow-section">
              <div className="pm-flow-title">📊 执行流程图</div>
              <ProgramFlowChart detail={detail} />
            </div>
            {/* 节点详情列表（折叠式，保留原始信息） */}
            <details className="pm-nodes-detail">
              <summary>节点详情（{art.nodes.length} 个）</summary>
              <div className="pm-nodes">
                {art.nodes.map((n) => (
                  <div className="pm-node" key={n.id}>
                    <span className="pm-node-id">{n.id}</span>
                    <span className="pm-node-kind">
                      {n.kind === "tool" ? `🔧 tool:${n.tool}` : n.kind === "llm" ? `🧠 llm${n.tier ? ` · tier:${n.tier}` : ""}` : n.kind}
                    </span>
                    {n.kind === "llm" && n.prompt && <span className="pm-node-prompt">{n.prompt.slice(0, 90)}{n.prompt.length > 90 ? "…" : ""}</span>}
                    {n.retry ? <span className="pm-node-retry">重试×{n.retry}</span> : null}
                  </div>
                ))}
              </div>
            </details>
            {art.acceptance && art.acceptance.tests.length > 0 && (
              <div className="pm-tests">
                <span className="pm-label">验收命令</span>
                {art.acceptance.tests.map((t) => <code className="pm-test" key={t}>{t}</code>)}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/* ===== 程序面板主体 ===== */

export default function ProgramsPanel() {
  const [data, setData] = useState<{
    routing_enabled: boolean;
    programs: ProgramSummary[];
    count: number;
  } | null>(null);
  const [curves, setCurves] = useState<Record<string, AmortizeCurve | "pending">>({});
  const [loadErr, setLoadErr] = useState("");
  const [running, setRunning] = useState("");
  const [ab, setAb] = useState<AbBenchState>(idleAb());
  const [abVersion, setAbVersion] = useState(1);
  // 管理抽屉：详情 get + 路由开关/触发词/删除
  const [managePid, setManagePid] = useState<string | null>(null);
  const [detail, setDetail] = useState<ProgramDetail | null>(null);
  const [editing, setEditing] = useState<{ id: string; detail: ProgramDetail | null } | null>(null);
  const [detailErr, setDetailErr] = useState("");
  const [mgmtBusy, setMgmtBusy] = useState("");

  const load = useCallback(() => {
    fetchPrograms()
      .then(setData)
      .catch((e) => setLoadErr(String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  // 挂载/切回 programs 视图自动恢复最近一次完成的 A/B 结果（localStorage）。
  // 覆盖「跑完切走 / 跑动中切走 / 刷新页面」后图消失的三种场景——只有 done/error
  // 终态才恢复，半程中断态不弹（提示重跑更干净）。
  useEffect(() => {
    if (!data) return;
    const saved = loadAb();
    if (saved && (saved.ab.phase === "done" || saved.ab.phase === "error")
      && data.programs.some((p) => p.id === saved.ab.pid)) {
      setAb(saved.ab);
      setAbVersion(saved.ver);
    }
  }, [data]);

  const setRouting = async (enabled: boolean) => {
    try {
      await programPost({ action: "set_routing", enabled });
      setData((d) => (d ? { ...d, routing_enabled: enabled } : d));
    } catch { /* 开关失败保持原状态，下次刷新纠正 */ }
  };

  const runBaseline = async (p: ProgramSummary) => {
    setRunning(p.id);
    try {
      // 基线任务文案取工件自带描述（后端 list_programs 的 task_description），
      // 不再硬编码「记忆体检」——注册第二个程序后基线会跑错任务。
      const msg = p.task_description || p.id;
      await programPost({ action: "baseline", program_id: p.id, message: msg });
      await loadCurve(p.id);
      load();
    } catch { /* 失败静默，刷新后看账本 */ }
    setRunning("");
  };

  const loadCurve = async (pid: string) => {
    setCurves((c) => ({ ...c, [pid]: "pending" }));
    try {
      const res = await programPost({ action: "amortize", program_id: pid, runs: 10 });
      setCurves((c) => ({ ...c, [pid]: res as unknown as AmortizeCurve }));
    } catch (e) {
      setCurves((c) => ({ ...c, [pid]: "pending" }));
    }
  };

  /* A/B：串行 baseline → run → amortize，隔离线程。每阶段结果即时写 localStorage
     （写入不依赖组件存活）→ 跑动中切走组件卸载也不丢，回来 mount 自动恢复。 */
  const runAb = async (p: ProgramSummary) => {
    if (ab.phase === "baseline" || ab.phase === "run" || ab.phase === "curve") return;
    const pid = p.id;
    const msg = p.task_description || p.id;
    const thread = `ab-${pid}-${Date.now()}`; // 独立线程：不污染主对话、双方冷启动公平
    setAbVersion(p.version);
    let acc: AbBenchState = { pid, phase: "baseline", loop: null, prog: null, curve: null, loopMs: null, progMs: null };
    saveAb(acc, p.version);   // 清掉旧完成态
    setAb(acc);
    try {
      let t0 = performance.now();
      const loopRes = (await programPost({ action: "baseline", program_id: pid, message: msg, thread_id: thread })) as unknown as RunProbeResult;
      acc = { ...acc, loop: loopRes, loopMs: Math.round(performance.now() - t0), phase: "run" };
      setAb(acc); saveAb(acc, p.version);

      t0 = performance.now();
      const progRes = (await programPost({ action: "run", program_id: pid, message: msg, thread_id: thread })) as unknown as RunProbeResult;
      acc = { ...acc, prog: progRes, progMs: Math.round(performance.now() - t0), phase: "curve" };
      setAb(acc); saveAb(acc, p.version);

      const curveRes = (await programPost({ action: "amortize", program_id: pid, runs: 10 })) as unknown as AmortizeCurve;
      acc = { ...acc, curve: curveRes, phase: "done" };
      setAb(acc); saveAb(acc, p.version);
      void loadCurve(pid); // 卡片小曲线同步
    } catch (e) {
      acc = { ...acc, phase: "error", err: String(e) };
      setAb(acc); saveAb(acc, p.version);
    }
  };

  const busy = ab.phase === "baseline" || ab.phase === "run" || ab.phase === "curve";
  const activePid = data?.programs.find((p) => p.id === ab.pid);
  const showBench = ab.phase !== "idle" || !!activePid;

  /* ---- 管理动作 ---- */
  const patchProg = (pid: string, patch: Partial<ProgramSummary>) =>
    setData((d) => (d ? { ...d, programs: d.programs.map((x) => (x.id === pid ? { ...x, ...patch } : x)) } : d));

  const openManage = async (p: ProgramSummary) => {
    if (managePid === p.id) { setManagePid(null); return; }
    setManagePid(p.id); setDetail(null); setDetailErr(""); setMgmtBusy("get");
    try {
      const res = (await programPost({ action: "get", program_id: p.id })) as { id: string; artifact?: unknown };
      setDetail({ id: p.id, artifact: res.artifact as ProgramDetail["artifact"] });
    } catch (e) { setDetailErr(String(e)); }
    setMgmtBusy("");
  };

  const toggleEnabled = async (p: ProgramSummary, enabled: boolean) => {
    setMgmtBusy("toggle");
    try {
      const res = (await programPost({ action: "set_enabled", program_id: p.id, enabled })) as {
        ok: boolean; routed?: boolean; note?: string;
      };
      if (res.ok) patchProg(p.id, { routed: !!res.routed });
      else setDetailErr(String(res.note ?? "切换失败"));
      load();
    } catch (e) { setDetailErr(String(e)); }
    setMgmtBusy("");
  };

  const deleteProg = async (p: ProgramSummary) => {
    setMgmtBusy("delete");
    try {
      await programPost({ action: "delete", program_id: p.id });
      if (managePid === p.id) setManagePid(null);
      load();
    } catch (e) { setDetailErr(String(e)); }
    setMgmtBusy("");
  };

  const currManage = data?.programs.find((p) => p.id === managePid) ?? null;

  return (
    <div className="pp-wrap">
      <div className="pp-toolbar">
        <span className="pp-title">程序注册表（{data?.count ?? 0}）</span>
        <div className="pp-routing">
          <span title="开启后：命中已注册程序的请求自动走编译路径（未命中仍走 loop）">自动路由</span>
          <Switch checked={!!data?.routing_enabled} onChange={(v) => void setRouting(v)} />
        </div>
        <Button size="sm" variant="primary" onClick={() => setEditing({ id: "", detail: null })}>＋ 新建</Button>
        <Button size="sm" variant="ghost" onClick={load} title="重新加载注册表">刷新</Button>
      </div>

      {editing && (
        <ProgramEditor
          initial={editing.detail}
          initialId={editing.id}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); setManagePid(null); setDetail(null); load(); }}
        />
      )}

      {showBench && (
        <AbBench
          ab={ab}
          ver={abVersion}
          onRun={() => activePid && void runAb(activePid)}
          onClose={() => {
            localStorage.removeItem(AB_LS_KEY); // 主动收起 = 丢弃缓存，避免切回又自动弹出
            setAb(idleAb());
          }}
        />
      )}

      {!data ? (
        <Skeleton rows={3} />
      ) : data.programs.length === 0 ? (
        <Empty
          icon="🧩"
          text="还没有注册的程序——用 POST /api/program {action:'register', path:'programs/xxx.json'} 注册工件"
        />
      ) : (
        data.programs.map((p) => {
          const cv = curves[p.id];
          const managing = managePid === p.id;
          return (
            <div className="pp-card" key={p.id}>
              <div className="pp-card-head">
                <span className="pp-id">◆ {p.id}</span>
                <span className="pp-ver">v{p.version}</span>
                <Badge tone={p.has_acceptance ? "ok" : "warn"}>
                  {p.has_acceptance ? "验收 ✓" : p.run_verified ? "真跑验证 ✓" : "无验收"}
                </Badge>
                <Badge tone={p.routed ? "ok" : "muted"}>{p.routed ? "路由中" : "已下线"}</Badge>
                <Badge tone="muted">{p.persisted ? "💾 已落盘" : "仅内存"}</Badge>
              </div>
              <div className="pp-meta">
                {p.nodes} 节点
                {p.match_keywords.length > 0 && <> · 触发词「{p.match_keywords.join("、")}」</>}
                {p.match_regex && <> · 正则 {p.match_regex}</>}
              </div>
              <div className="pp-actions">
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busy}
                  loading={ab.pid === p.id && busy}
                  onClick={() => void runAb(p)}
                  title="A/B 演示：同任务串行跑 loop 基线 + 编译程序，左右并排比答案/成本/步数/耗时"
                >
                  ⚡ A/B 演示
                </Button>
                <Button size="sm" variant="ghost" onClick={() => void loadCurve(p.id)}>
                  摊销曲线
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={running === p.id}
                  loading={running === p.id}
                  onClick={() => void runBaseline(p)}
                  title="跑一次默认 loop（同任务），作为摊销曲线的真分母（耗 token）"
                >
                  跑基线对比
                </Button>
                <Button size="sm" variant="ghost" onClick={() => void openManage(p)} title="详情 / 编辑触发词 / 路由开关 / 删除">
                  {managing ? "收起管理" : "管理"}
                </Button>
              </div>
              {managing && currManage && (
                <ProgramManage
                  p={currManage}
                  detail={detail}
                  detailErr={detailErr}
                  busy={!!mgmtBusy}
                  onToggle={(v) => void toggleEnabled(currManage, v)}
                  onDelete={() => void deleteProg(currManage)}
                  onEdit={(d) => setEditing({ id: p.id, detail: d })}
                  onClose={() => { setManagePid(null); setDetail(null); setDetailErr(""); }}
                />
              )}
              {cv === "pending" && <Skeleton rows={2} />}
              {cv && cv !== "pending" && (
                <div className="pp-curve-wrap">
                  <CurveSvg curve={cv} />
                  <div className="pp-legend">
                    <span className="lg-prog">— 程序累计</span>
                    <span className="lg-loop">-- loop 累计</span>
                    {cv.baseline_estimated ? (
                      <span className="lg-warn"><AlertTriangle size={11} /> 无 loop 基线，曲线不可信（先跑基线对比）</span>
                    ) : (
                      <span className="lg-cross">交叉点：第 {cv.crossover_run ?? "—"} 次</span>
                    )}
                  </div>
                </div>
              )}
            </div>
          );
        })
      )}
      {loadErr && <div className="pp-err">加载失败：{loadErr}</div>}
    </div>
  );
}
