import { useEffect, useMemo, useState, lazy, Suspense } from "react";
import { useTrace } from "../store/trace";
import { useUi } from "../store/ui";
import { useConsole } from "../store/console";
import { buildTraceView } from "../lib/traceView";
import { fmtPct } from "../lib/pricing";
import { fmtMs, relSec, prettyJson } from "../lib/format";
import type { TraceFin, TraceRow, TraceSep } from "../types";
import LogsPane from "./settings/LogsPane";
import ArtifactsPanel from "./ArtifactsPanel";
// 程序面板（~26KB，含 A/B 演示台 + 摊销曲线）懒加载：切到"程序"tab 才下载
const ProgramsPanel = lazy(() => import("./ProgramsPanel"));
import InboxPanel from "./InboxPanel";
import { Tabs, Button } from "./ui";
import {
  AlertTriangle,
  ChevronDown,
  Brain,
  Lightbulb,
  Ruler,
  CheckCircle,
  XCircle,
  Database,
  ChevronLeft,
  ChevronRight,


  Clock,
  Coins,
} from "../lib/icons";

function isErrRow(r: TraceRow): boolean {
  return r.status === "error" || r.tool?.ok === false;
}

function TokenChart({ points }: { points: number[] }) {
  const W = 340;
  const H = 62;
  if (points.length < 2) return null;
  const max = Math.max(...points, 1);
  const step = W / (points.length - 1);
  const coords = points.map((p, i) => [i * step, H - (p / max) * (H - 6) - 3] as const);
  const path = coords.map((c, i) => (i === 0 ? "M" : "L") + c[0].toFixed(1) + " " + c[1].toFixed(1)).join(" ");
  const area =
    `M0 ${H} ` + coords.map((c) => "L" + c[0].toFixed(1) + " " + c[1].toFixed(1)).join(" ") + ` L${W} ${H} Z`;

  return (
    <svg className="tc-svg" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none">
      <defs>
        <linearGradient id="tkGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="rgba(255,92,158,.35)" />
          <stop offset="100%" stopColor="rgba(255,92,158,0)" />
        </linearGradient>
      </defs>
      <path d={area} fill="url(#tkGrad)" />
      <path d={path} fill="none" stroke="#ff5c9e" strokeWidth="1.6" />
    </svg>
  );
}

function NodeRow({ row, base }: { row: TraceRow; base: number }) {
  const [open, setOpen] = useState(false);
  const cls = row.running ? "run" : isErrRow(row) ? "err" : "done";
  return (
    <div className={`tp-node ${cls}${open ? " open" : ""} clickable`} onClick={() => setOpen((v) => !v)}>
      <span className="st" />
      <span className="nm">
        {row.node}
        {row.step != null ? ` #${row.step}` : ""}
        {row.tool ? ` · ${row.tool.name}` : ""}
      </span>
      <span className="tl">+{relSec(row.ts, base)}s</span>
      {row.dur != null ? <span className="tk">{fmtMs(row.dur)}</span> : null}
      {row.warns ? <span className="tk warn"><AlertTriangle size={11} />{row.warns}</span> : null}
      <span className="tp-x"><ChevronDown size={12} /></span>
      {open && (
        <div className="tp-detail" onClick={(e) => e.stopPropagation()}>
          {row.tool?.args != null && <pre className="tp-args">{prettyJson(row.tool.args)}</pre>}
          {row.tool?.error && <div className="tp-errline"><AlertTriangle size={12} /> {row.tool.error}</div>}
          {row.input && (
            <>
              <div className="tp-io-label"><Brain size={12} /> LLM 输入预览</div>
              <pre className="tp-io io-in">{row.input}</pre>
            </>
          )}
          {row.output && (
            <>
              <div className="tp-io-label"><Lightbulb size={12} /> 决策输出原文</div>
              <pre className="tp-io io-out">{row.output}</pre>
            </>
          )}
          {row.detail?.steps && row.detail.steps.length > 0 && (
            <div className="tp-plan">
              {row.detail.steps.map((s, i) => {
                const text = typeof s === "string" ? s : (s?.goal ?? "");
                const tool = typeof s === "string" ? "" : (s?.tool ?? "");
                return (
                  <div className="tp-plan-step" key={i}>
                    <span className="tp-plan-no">{i + 1}</span>
                    <span>
                      {text}
                      {tool ? <em className="tp-plan-tool"> · {tool}</em> : null}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
          {row.detail?.context_compressed && (
            <div className="tp-ctx" title="token 预算监控触发：旧历史已压成摘要">
              <Ruler size={12} /> 上下文已压缩（丢弃 {row.detail.context_compressed.dropped} 条旧消息 · 摘要 {row.detail.context_compressed.summary_len} 字）
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function FinRow({ fin }: { fin: TraceFin }) {
  return (
    <div className={`tp-node fin${fin.ok ? "" : " err"}`}>
      <span className="st" />
      <span className="nm">
        {fin.ok ? <><CheckCircle size={13} /> 第 {fin.run} 轮完成</> : <><XCircle size={13} /> 第 {fin.run} 轮失败</>}
        {fin.total_steps != null ? ` · ${fin.total_steps} 步` : ""}
        {fin.duration_ms != null ? ` · ${fmtMs(fin.duration_ms)}` : ""}
      </span>
      {fin.tokens?.total_tokens != null && <span className="tk">{fin.tokens.total_tokens} tok</span>}
      {fin.cacheHitRate != null && (
        <span className="tk cache" title="缓存命中率（命中 / 输入总数）"><Database size={11} /> 命中 {fmtPct(fin.cacheHitRate)}</span>
      )}

      {fin.error && <div className="tp-errline" style={{ flexBasis: "100%" }}><AlertTriangle size={12} /> {fin.error}</div>}
    </div>
  );
}

function SepRow({ sep }: { sep: TraceSep }) {
  return (
    <div className="tp-sep">
      <span className="tp-sep-line" />
      <span className="tp-sep-txt">第 {sep.run} 轮 · {new Date(sep.ts).toLocaleTimeString("zh-CN")}</span>
      <span className="tp-sep-line" />
    </div>
  );
}

/* ================= 右侧实时轨迹面板 ================= */
export default function TracePanel() {
  const events = useTrace((s) => s.events);
  const collapsed = useTrace((s) => s.collapsed);
  const toggleCollapsed = useTrace((s) => s.toggleCollapsed);
  const sendStart = useTrace((s) => s.sendStart);
  const traceLoading = useTrace((s) => s.loading);
  const rightView = useUi((s) => s.rightView);
  const setRightView = useUi((s) => s.setRightView);
  const model = useConsole((s) => s.settings.model);

  // 收件箱徽标：跨会话聚合待审批数（挂起的 agent 卡在各会话里，顶层面板要看得见）
  const pendingCount = useConsole((s) =>
    Object.values(s.sessions || {}).reduce(
      (n, sess) => n + (sess.messages || []).filter((m) => m.pending).length, 0));
  // 性能监控：缓存命中率 + 连接池状态（/api/performance，每 30s 轮询）
  const [perf, setPerf] = useState<{ cache?: { size?: number; max_size?: number; hit_rate?: number; hits?: number; misses?: number }; pool?: { pool_hits?: number; pool_misses?: number; total_acquired?: number } } | null>(null);

  useEffect(() => {
    const load = () => {
      fetch("/api/performance")
        .then((r) => r.json())
        .then((raw) => {
          const d = raw.ok ? raw.data : raw;
          if (d && (d.cache || d.pool)) setPerf(d);
        })
        .catch(() => {});
    };
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, []);















  const view = useMemo(() => buildTraceView(events, model), [events, model]);


  return (
    <aside id="tracePanel" className={"panel" + (collapsed ? " collapsed" : "")} aria-label="执行轨迹与运行日志">
      <div className="tp-head">
        <Button variant="ghost" size="icon" icon={collapsed ? <ChevronRight /> : <ChevronLeft />} onClick={toggleCollapsed} title={collapsed ? "展开" : "折叠"} />
        <div className="tp-tabs">
          <Tabs
            value={rightView}
            onChange={setRightView}
            variant="pill"
            options={[
              { id: "trace", label: "轨迹" },
              { id: "logs", label: "运行日志" },
              { id: "artifacts", label: "产物" },
              { id: "programs", label: "程序" },
              { id: "inbox", label: pendingCount > 0 ? `收件箱 ${pendingCount}` : "收件箱" },
            ]}
          />
        </div>
      </div>

      {!collapsed && (rightView === "logs" ? (
        <LogsPane />
      ) : rightView === "artifacts" ? (
        <ArtifactsPanel />
      ) : rightView === "programs" ? (
        <Suspense fallback={null}>
          <ProgramsPanel />
        </Suspense>
      ) : rightView === "inbox" ? (
        <InboxPanel />
      ) : (
        <>

          {traceLoading && events.length === 0 && (
            <div className="tp-loading">
              <span className="tp-loading-dot" />
              加载执行轨迹…
            </div>
          )}

          {perf && (perf.cache || perf.pool) && (
            <div className="tp-metrics" title="性能监控：缓存命中率 + 连接池状态">
              {perf.cache && perf.cache.hit_rate !== undefined && (
                <span title={`缓存命中率 ${(perf.cache.hit_rate * 100).toFixed(1)}%（${perf.cache.hits} 命中 / ${perf.cache.misses} 未命中）`}>
                  缓存 {(perf.cache.hit_rate * 100).toFixed(0)}%
                </span>
              )}
              {perf.cache && perf.cache.size !== undefined && perf.cache.max_size && (
                <span title={`缓存条目 ${perf.cache.size}/${perf.cache.max_size}`}>
                  {perf.cache.size}/{perf.cache.max_size}
                </span>
              )}
              {perf.pool && perf.pool.pool_hits !== undefined && perf.pool.pool_misses !== undefined && (perf.pool.pool_hits + perf.pool.pool_misses) > 0 && (
                <span title={`连接池命中率 ${((perf.pool.pool_hits / (perf.pool.pool_hits + perf.pool.pool_misses)) * 100).toFixed(1)}%`}>
                  池 {((perf.pool.pool_hits / (perf.pool.pool_hits + perf.pool.pool_misses)) * 100).toFixed(0)}%
                </span>
              )}
              {perf.pool && perf.pool.total_acquired !== undefined && perf.pool.total_acquired > 0 && (
                <span title={`连接池累计获取 ${perf.pool.total_acquired} 次`}>
                  获取 {perf.pool.total_acquired}
                </span>
              )}
            </div>
          )}








          {view.summary && (
            <div className="tp-sum" style={{ padding: "0 12px 10px" }}>
              <div className="tp-stat">
                <b>{view.summary.steps}</b>
                <span>步数</span>
              </div>
              <div className="tp-stat">
                <b>{fmtMs(view.summary.totalMs)}</b>
                <span>耗时</span>
              </div>
              <div className="tp-stat">
                <b>{view.summary.tokens}</b>
                <span>Token</span>
              </div>
              <div className="tp-stat">
                <b>{view.summary.nTools}</b>
                <span>工具</span>
              </div>
              <div className="tp-stat">
                <b>{view.summary.nLlm}</b>
                <span>模型</span>
              </div>
              <div className={"tp-stat" + (view.summary.nErr ? " err" : "")}>
                <b>{view.summary.nErr}</b>
                <span>错误</span>
              </div>
            </div>
          )}

          {view.charts && (
            <div id="traceCharts">
              <div className="tc-title"><Clock size={13} /> 节点耗时（最近 8 个）</div>
              <div className="tc-card">
                {view.charts.bars.map((b, i) => (
                  <div className="tc-row" key={i}>
                    <span className="tc-name" title={b.node}>
                      {b.name}
                    </span>
                    <span className="tc-track">
                      <span className={"tc-bar" + (b.err ? " err" : "")} style={{ width: b.pct + "%" }} />
                    </span>
                    <span className="tc-ms">{fmtMs(b.ms)}</span>
                  </div>
                ))}
              </div>
              <div className="tc-title">
                <Coins size={13} /> Token 累计 · <span className="tc-total">{view.charts.total}</span>
              </div>
              <div className="tc-card">
                <TokenChart points={view.charts.points} />
              </div>
            </div>
          )}

          <div id="traceBody">
            {view.items.length === 0 ? (
              <div className="tp-empty">
                还没有执行轨迹。
                <br />
                发送消息后，这里会实时显示每一步的工具调用与耗时。
              </div>
            ) : (
              view.items.map((it) => {
                if (it.kind === "sep") return <SepRow key={it.key} sep={it} />;
                if (it.kind === "fin") return <FinRow key={it.key} fin={it} />;
                return <NodeRow key={it.key} row={it} base={sendStart} />;
              })
            )}
          </div>
        </>
      ))}
    </aside>
  );
}
