import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchPrograms, programPost } from "../lib/api";
import { useUi, toast, askConfirm } from "../store/ui";
import type { ProgramDetail, ProgramSummary } from "../types";
import {
  Zap, X, RefreshCw, Search, Play, Trash2,
  ChevronDown, ChevronRight, Sparkles, Clock, Check, Layers,
} from "../lib/icons";

type FilterMode = "all" | "routed" | "candidate";

function fmtLatency(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export default function ProgramsView() {
  const open = useUi((s) => s.programsOpen);
  const close = useUi((s) => s.closePrograms);
  const setPrefillText = useUi((s) => s.setPrefillText);

  const [programs, setPrograms] = useState<ProgramSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<FilterMode>("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, ProgramDetail["artifact"]>>({});
  const [loadingDetail, setLoadingDetail] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchPrograms();
      setPrograms(res.programs || []);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void load();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !useUi.getState().confirmMsg) {
        e.preventDefault();
        e.stopPropagation();
        close();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, load, close]);

  const stats = useMemo(() => {
    let routed = 0;
    let candidate = 0;
    let verifiedRuns = 0;
    let latencySum = 0;
    let latencyWeight = 0;
    for (const p of programs) {
      if (p.routed) routed++;
      else if (p.automatic_candidate) candidate++;
      const perf = p.performance;
      const bizVerified = p.feedback?.business?.verified || 0;
      const runVerified = perf?.verified_runs || 0;
      verifiedRuns += Math.max(bizVerified, runVerified);
      if (perf?.avg_latency_ms != null && runVerified > 0) {
        latencySum += perf.avg_latency_ms * runVerified;
        latencyWeight += runVerified;
      }
    }
    return {
      total: programs.length,
      routed,
      candidate,
      verifiedRuns,
      avgLatencyMs: latencyWeight > 0 ? latencySum / latencyWeight : null,
    };
  }, [programs]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return programs.filter((p) => {
      if (filter === "routed" && !p.routed) return false;
      if (filter === "candidate" && !p.automatic_candidate) return false;
      if (!q) return true;
      const params = Object.keys(p.input_schema?.properties || {}).join(" ");
      const hay = `${p.id} ${p.capability} ${p.task_description} ${params}`.toLowerCase();
      return hay.includes(q);
    });
  }, [programs, query, filter]);

  const toggleExpand = async (pid: string) => {
    if (expandedId === pid) {
      setExpandedId(null);
      return;
    }
    setExpandedId(pid);
    if (details[pid]) return;
    setLoadingDetail(pid);
    try {
      const res = await programPost({ action: "get", program_id: pid });
      const art = (res as unknown as ProgramDetail)?.artifact;
      if (art) setDetails((prev) => ({ ...prev, [pid]: art }));
    } catch {
      toast("加载程序步骤失败");
    } finally {
      setLoadingDetail(null);
    }
  };

  const handleToggleEnabled = async (p: ProgramSummary) => {
    setBusyId(p.id);
    try {
      await programPost({ action: "set_enabled", program_id: p.id, enabled: !p.routed });
      toast(p.routed ? "已停用自动复用" : "已恢复自动复用");
      await load();
    } catch (e) {
      toast((e as Error)?.message || "状态切换失败");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = (p: ProgramSummary) => {
    askConfirm(`确定彻底删除程序「${p.capability || p.id}」吗？`, async () => {
      setBusyId(p.id);
      try {
        await programPost({ action: "delete", program_id: p.id });
        toast("程序已删除");
        setExpandedId((cur) => (cur === p.id ? null : cur));
        await load();
      } catch (e) {
        toast((e as Error)?.message || "删除失败");
      } finally {
        setBusyId(null);
      }
    });
  };

  const handleTryRun = (p: ProgramSummary) => {
    const paramNames = Object.keys(p.input_schema?.properties || {});
    const prompt = paramNames.length > 0
      ? `请复用程序 ${p.id}（参数：${paramNames.join("、")}），帮我：`
      : `@program ${p.id}`;
    setPrefillText(prompt);
    close();
    setTimeout(() => {
      const ta = document.getElementById("msgInput") as HTMLTextAreaElement | null;
      if (ta) {
        ta.focus();
        ta.setSelectionRange(ta.value.length, ta.value.length);
      }
    }, 60);
  };

  if (!open) return null;

  return (
    <div className="art-view-overlay" onClick={close}>
      <div className="art-view prog-view" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true" aria-label="程序库">
        <div className="art-view-head">
          <div className="art-view-title">
            <Zap size={18} />
            <span>程序库</span>
            <span className="prog-view-sub">自动蒸馏的可复用确定性流程</span>
          </div>
          <div className="prog-view-head-acts">
            <button className="mini-btn" onClick={() => void load()} disabled={loading} title="刷新列表">
              <RefreshCw size={13} /> 刷新
            </button>
            <button className="art-view-close" onClick={close} title="关闭 (Esc)">
              <X size={18} />
            </button>
          </div>
        </div>

        <div className="prog-lib-body">
          <div className="prog-lib-stats">
            <div className="prog-stat-card">
              <div className="prog-stat-label"><Layers size={13} /> 已沉淀程序</div>
              <div className="prog-stat-val">{stats.total}</div>
              <div className="prog-stat-sub">已毕业 {stats.routed} · 自动候选 {stats.candidate}</div>
            </div>
            <div className="prog-stat-card">
              <div className="prog-stat-label"><Check size={13} /> 累计复用验收</div>
              <div className="prog-stat-val">{stats.verifiedRuns}</div>
              <div className="prog-stat-sub">经真实产物与步骤校验通过</div>
            </div>
            <div className="prog-stat-card">
              <div className="prog-stat-label"><Clock size={13} /> 平均复用耗时</div>
              <div className="prog-stat-val">{fmtLatency(stats.avgLatencyMs)}</div>
              <div className="prog-stat-sub">确定性节点直跑 · 自动降本提速</div>
            </div>
          </div>

          <div className="prog-lib-toolbar">
            <label className="prog-lib-search">
              <Search size={13} />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="筛选能力描述、程序 ID 或参数名…"
              />
            </label>
            <div className="prog-lib-filters">
              {([
                ["all", `全部 (${stats.total})`],
                ["routed", `已毕业 (${stats.routed})`],
                ["candidate", `自动候选 (${stats.candidate})`],
              ] as [FilterMode, string][]).map(([id, label]) => (
                <button
                  key={id}
                  className={"prog-filter-btn" + (filter === id ? " active" : "")}
                  onClick={() => setFilter(id)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="prog-lib-list">
            {loading && programs.length === 0 ? (
              <div className="prog-lib-empty">加载中…</div>
            ) : filtered.length === 0 ? (
              <div className="prog-lib-empty">
                <Sparkles size={20} />
                <div>{programs.length === 0 ? "暂无已沉淀程序" : "没有匹配的程序"}</div>
                <p>完成一次含文件产物或结构化查询的任务后，系统会自动蒸馏并提取可复用参数。</p>
              </div>
            ) : (
              filtered.map((p) => {
                const params = Object.keys(p.input_schema?.properties || {});
                const isExp = expandedId === p.id;
                const art = details[p.id];
                const biz = p.feedback?.business;
                const perf = p.performance;
                const verifiedCount = Math.max(biz?.verified || 0, perf?.verified_runs || 0);
                const statusLabel = p.invalid_reason
                  ? "已失效"
                  : p.routed
                  ? "已毕业"
                  : p.automatic_candidate
                  ? "自动候选"
                  : "已停用";
                const statusCls = p.invalid_reason
                  ? "err"
                  : p.routed
                  ? "ok"
                  : p.automatic_candidate
                  ? "cand"
                  : "muted";

                return (
                  <div key={p.id} className="prog-card">
                    <div className="prog-card-top">
                      <div className="prog-card-main">
                        <div className="prog-card-title-row">
                          <span className={`prog-status-badge ${statusCls}`}>{statusLabel}</span>
                          <span className="prog-card-title">{p.capability || p.task_description || p.id}</span>
                        </div>
                        <div className="prog-card-meta">
                          <code>{p.id}</code>
                          <span>v{p.version}</span>
                          <span>{p.nodes} 节点</span>
                          {verifiedCount > 0 && <span>已验收 {verifiedCount} 次</span>}
                          {biz?.sample_sufficient && biz.success_rate != null && (
                            <span>成功率 {Math.round(biz.success_rate * 100)}%</span>
                          )}
                          {perf?.avg_latency_ms != null && (
                            <span>均耗 {fmtLatency(perf.avg_latency_ms)}</span>
                          )}
                        </div>
                      </div>
                      <div className="prog-card-actions">
                        <button className="mini-btn" onClick={() => handleTryRun(p)} title="在对话中调用此程序">
                          <Play size={12} /> 复用
                        </button>
                        <button
                          className="mini-btn"
                          onClick={() => void handleToggleEnabled(p)}
                          disabled={busyId === p.id}
                        >
                          {p.routed ? "停用" : "启用"}
                        </button>
                        <button
                          className="mini-btn danger"
                          onClick={() => handleDelete(p)}
                          disabled={busyId === p.id}
                          title="删除程序"
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    </div>

                    {params.length > 0 && (
                      <div className="prog-card-params">
                        <span className="prog-param-label">参数：</span>
                        {params.map((k) => (
                          <code key={k} className="prog-param-chip">{k}</code>
                        ))}
                      </div>
                    )}

                    {p.invalid_reason && (
                      <div className="prog-card-warn">⚠ {p.invalid_reason}</div>
                    )}

                    <div className="prog-card-foot">
                      <button className="prog-expand-link" onClick={() => void toggleExpand(p.id)}>
                        {isExp ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        {isExp ? "收起执行流程" : "查看节点步骤流"}
                      </button>
                    </div>

                    {isExp && (
                      <div className="prog-flow-box">
                        {loadingDetail === p.id ? (
                          <div className="prog-flow-loading">读取节点拓扑…</div>
                        ) : art?.nodes?.length ? (
                          <div className="prog-flow-chain">
                            {art.nodes.map((n, idx) => (
                              <div key={n.id} className="prog-flow-step">
                                <span className="prog-flow-idx">{idx + 1}</span>
                                <span className="prog-flow-kind">{n.kind}</span>
                                <span className="prog-flow-detail">
                                  {n.tool || (n.tier ? `合成 (${n.tier})` : n.id)}
                                </span>
                              </div>
                            ))}
                          </div>
                        ) : (
                          <div className="prog-flow-loading">暂无节点详情</div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
