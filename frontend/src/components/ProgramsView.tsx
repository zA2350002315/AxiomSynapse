import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { fetchPrograms, programPost } from "../lib/api";
import { useUi, toast, askConfirm } from "../store/ui";
import type { ProgramDetail, ProgramSummary } from "../types";
import {
  Zap, X, RefreshCw, Search, Play, Trash2,
  ChevronDown, ChevronRight, Sparkles, Clock, Check, Layers, Loader2, Send,
} from "../lib/icons";

type FilterMode = "all" | "routed" | "candidate";

interface SchemaProp {
  type?: string;
  description?: string;
  default?: unknown;
}

interface InlineRunResult {
  ok: boolean;
  ms: number;
  reply: string;
  error?: string;
  graduated?: boolean;
  status?: string;
}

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
  const [selectedNodeByProg, setSelectedNodeByProg] = useState<Record<string, string | null>>({});
  const [details, setDetails] = useState<Record<string, ProgramDetail["artifact"]>>({});
  const [loadingDetail, setLoadingDetail] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  // Interactive inline runner state
  const [runnerOpenId, setRunnerOpenId] = useState<string | null>(null);
  const [runValues, setRunValues] = useState<Record<string, string>>({});
  const [runMessage, setRunMessage] = useState("");
  const [runningId, setRunningId] = useState<string | null>(null);
  const [runResults, setRunResults] = useState<Record<string, InlineRunResult>>({});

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
      if (art) {
        setDetails((prev) => ({ ...prev, [pid]: art }));
        if (art.nodes?.length) {
          setSelectedNodeByProg((prev) => ({ ...prev, [pid]: art.nodes[0].id }));
        }
      }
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
        setRunnerOpenId((cur) => (cur === p.id ? null : cur));
        await load();
      } catch (e) {
        toast((e as Error)?.message || "删除失败");
      } finally {
        setBusyId(null);
      }
    });
  };

  const toggleRunner = (p: ProgramSummary) => {
    if (runnerOpenId === p.id) {
      setRunnerOpenId(null);
      return;
    }
    const props = (p.input_schema?.properties || {}) as Record<string, SchemaProp>;
    const initVals: Record<string, string> = {};
    for (const [k, spec] of Object.entries(props)) {
      initVals[k] = spec?.default !== undefined && spec?.default !== null ? String(spec.default) : "";
    }
    setRunValues(initVals);
    setRunMessage(p.capability || p.task_description || p.id);
    setRunnerOpenId(p.id);
  };

  const executeInlineRun = async (p: ProgramSummary) => {
    const props = (p.input_schema?.properties || {}) as Record<string, SchemaProp>;
    const hasSchema = Object.keys(props).length > 0;
    const args: Record<string, unknown> = {};
    if (hasSchema) {
      for (const [k, spec] of Object.entries(props)) {
        const raw = runValues[k] ?? "";
        if (spec?.type === "integer") {
          const n = parseInt(raw, 10);
          args[k] = Number.isNaN(n) ? raw : n;
        } else if (spec?.type === "number") {
          const n = parseFloat(raw);
          args[k] = Number.isNaN(n) ? raw : n;
        } else if (spec?.type === "boolean") {
          args[k] = raw.trim().toLowerCase() === "true";
        } else {
          args[k] = raw;
        }
      }
    }
    setRunningId(p.id);
    const t0 = performance.now();
    try {
      const res = await programPost({
        action: "run",
        program_id: p.id,
        thread_id: `prog-try-${Date.now()}`,
        message: runMessage.trim() || p.capability || p.id,
        ...(hasSchema ? { arguments: args } : {}),
      });
      const ms = performance.now() - t0;
      const progInfo = (res.program as Record<string, unknown> | undefined) || {};
      const err = res.error ? String(res.error) : undefined;
      const ok = !err && progInfo.status !== "failed";
      setRunResults((prev) => ({
        ...prev,
        [p.id]: {
          ok,
          ms,
          reply: String(res.reply || ""),
          error: err,
          graduated: Boolean(progInfo.graduated),
          status: typeof progInfo.status === "string" ? progInfo.status : undefined,
        },
      }));
      toast(ok ? (progInfo.graduated ? "✓ 复用验证通过，程序已自动毕业！" : "✓ 程序执行并验收通过") : "程序运行未通过");
      void load();
    } catch (e) {
      setRunResults((prev) => ({
        ...prev,
        [p.id]: {
          ok: false,
          ms: performance.now() - t0,
          reply: "",
          error: (e as Error)?.message || "调用失败",
        },
      }));
    } finally {
      setRunningId(null);
    }
  };

  const sendToChat = (p: ProgramSummary) => {
    const paramNames = Object.keys(p.input_schema?.properties || {});
    const prompt = paramNames.length > 0
      ? `@program ${p.id} `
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
            <span className="prog-view-sub">自动蒸馏的可复用确定性流程 · 支持参数直跑与节点检视</span>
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
                const propsMap = (p.input_schema?.properties || {}) as Record<string, SchemaProp>;
                const params = Object.keys(propsMap);
                const isExp = expandedId === p.id;
                const isRunnerOpen = runnerOpenId === p.id;
                const art = details[p.id];
                const selectedNodeId = selectedNodeByProg[p.id] ?? art?.nodes?.[0]?.id ?? null;
                const selectedNode = art?.nodes?.find((n) => n.id === selectedNodeId) ?? null;
                const runRes = runResults[p.id];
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
                        <button
                          className={"mini-btn" + (isRunnerOpen ? " primary" : "")}
                          onClick={() => toggleRunner(p)}
                          title="展开内联参数试跑表单"
                        >
                          <Play size={12} /> {isRunnerOpen ? "收起试跑" : "试跑"}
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

                    {isRunnerOpen && (
                      <div className="prog-runner-box">
                        <div className="prog-runner-head">
                          <span><Play size={12} /> 参数直跑工作台</span>
                          <button type="button" className="prog-runner-chat-link" onClick={() => sendToChat(p)}>
                            <Send size={11} /> 带入对话输入框
                          </button>
                        </div>
                        <div className="prog-runner-grid">
                          <label className="prog-runner-field prog-runner-field-full">
                            <span>本次任务说明</span>
                            <input
                              type="text"
                              value={runMessage}
                              onChange={(e) => setRunMessage(e.target.value)}
                              placeholder="描述本次执行目标…"
                            />
                          </label>
                          {params.map((k) => {
                            const spec = propsMap[k] || {};
                            return (
                              <label key={k} className="prog-runner-field">
                                <span>
                                  <code>{k}</code>
                                  {spec.type ? <em>{spec.type}</em> : null}
                                </span>
                                <input
                                  type="text"
                                  value={runValues[k] ?? ""}
                                  onChange={(e) => setRunValues((prev) => ({ ...prev, [k]: e.target.value }))}
                                  placeholder={spec.description || (spec.default != null ? String(spec.default) : `输入 ${k}`)}
                                />
                              </label>
                            );
                          })}
                        </div>
                        <div className="prog-runner-foot">
                          <button
                            type="button"
                            className="mini-btn primary"
                            disabled={runningId === p.id}
                            onClick={() => void executeInlineRun(p)}
                          >
                            {runningId === p.id ? <><Loader2 size={12} className="spin" /> 执行中…</> : <><Play size={12} /> 立即运行</>}
                          </button>
                          <span className="prog-runner-tip">直接执行编译后的节点图并进行动态产物验收</span>
                        </div>
                        {runRes && (
                          <div className={`prog-runner-result ${runRes.ok ? "ok" : "err"}`}>
                            <div className="prog-runner-result-head">
                              <span>{runRes.ok ? "✓ 执行并验收通过" : "✗ 执行失败"}</span>
                              <span>耗时 {fmtLatency(runRes.ms)}</span>
                              {runRes.graduated && <span className="prog-status-badge ok">已自动毕业</span>}
                            </div>
                            <pre>{runRes.error || runRes.reply || "（无文本返回）"}</pre>
                          </div>
                        )}
                      </div>
                    )}

                    <div className="prog-card-foot">
                      <button className="prog-expand-link" onClick={() => void toggleExpand(p.id)}>
                        {isExp ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        {isExp ? "收起执行流程" : "查看交互式节点管道"}
                      </button>
                    </div>

                    {isExp && (
                      <div className="prog-flow-box">
                        {loadingDetail === p.id ? (
                          <div className="prog-flow-loading">读取节点拓扑…</div>
                        ) : art?.nodes?.length ? (
                          <>
                            <div className="prog-flow-chain">
                              {art.nodes.map((n, idx) => {
                                const isSel = selectedNode?.id === n.id;
                                return (
                                  <Fragment key={n.id}>
                                    <button
                                      type="button"
                                      className={"prog-flow-step" + (isSel ? " active" : "")}
                                      onClick={() => setSelectedNodeByProg((prev) => ({ ...prev, [p.id]: n.id }))}
                                      title="点击查看该节点参数与模板"
                                    >
                                      <span className="prog-flow-idx">{idx + 1}</span>
                                      <span className="prog-flow-kind">{n.kind}</span>
                                      <span className="prog-flow-detail">
                                        {n.tool || (n.tier ? `合成 (${n.tier})` : n.id)}
                                      </span>
                                    </button>
                                    {idx < art.nodes.length - 1 && (
                                      <span className="prog-flow-arrow" aria-hidden="true">→</span>
                                    )}
                                  </Fragment>
                                );
                              })}
                            </div>
                            {selectedNode && (
                              <div className="prog-node-inspector">
                                <div className="prog-node-inspector-head">
                                  <code>{selectedNode.id}</code>
                                  <span>类型：{selectedNode.kind}</span>
                                  {selectedNode.tool && <span>工具：{selectedNode.tool}</span>}
                                  {selectedNode.tier && <span>档位：{selectedNode.tier}</span>}
                                </div>
                                {selectedNode.args && Object.keys(selectedNode.args).length > 0 && (
                                  <pre>{JSON.stringify(selectedNode.args, null, 2)}</pre>
                                )}
                                {selectedNode.prompt && (
                                  <pre>{selectedNode.prompt}</pre>
                                )}
                                {selectedNode.template && (
                                  <pre>{selectedNode.template}</pre>
                                )}
                              </div>
                            )}
                          </>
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
