import { useEffect, useMemo, useRef, useState } from "react";
import { useTrace } from "../store/trace";
import { useConsole } from "../store/console";
import type { TraceEvent } from "../types";
import { Empty, Skeleton, Segmented } from "./ui";

/* ================= 精致版 Agent 执行 Trace =================
   - 双视图：时间线 / 耗时瀑布图
   - 类型筛选：全部/思考/工具/验证/回答
   - 统计仪表盘：总耗时/总token/工具数/LLM数/缓存命中率
   - 浅色卡片 + 左侧彩色边条（按类型）
   - 发光时间线圆点 + 渐变连线
   - 展开详情：规划步骤/参数/Token/LLM输入输出 */

interface ExecStep {
  id: string;
  type: "think" | "tool" | "verify" | "answer" | "other";
  title: string;
  status: "pending" | "running" | "success" | "failed";
  duration?: number;
  tokens?: number;
  promptTokens?: number;
  completionTokens?: number;
  cachedTokens?: number;
  cacheHit?: boolean;
  model?: string;
  toolName?: string;
  toolArgs?: unknown;
  toolError?: string;
  error?: string;
  planSteps?: string[];
  input?: string;
  output?: string;
}

const TYPE_COLORS: Record<string, { bar: string; glow: string; icon: string; label: string }> = {
  think:  { bar: "#b48ead", glow: "rgba(180,142,173,.35)",  icon: "🧠", label: "思考" },
  tool:   { bar: "#7c9eff", glow: "rgba(124,158,255,.35)",  icon: "🔧", label: "工具" },
  verify: { bar: "#1f9d61", glow: "rgba(31,157,97,.35)",    icon: "🛡️", label: "验证" },
  answer: { bar: "#e07aa0", glow: "rgba(224,122,160,.4)",   icon: "💬", label: "回答" },
  other:  { bar: "#9b8a92", glow: "rgba(155,138,146,.3)",   icon: "⚡", label: "其他" },
};

function classifyNode(node: string, ev?: TraceEvent): { type: ExecStep["type"]; title: string } {
  if (ev?.tool) return { type: "tool", title: ev.tool.name };
  if (node.includes("planner")) return { type: "think", title: "任务规划" };
  if (node.includes("final")) return { type: "answer", title: "生成回答" };
  if (node.includes("verify") || node.includes("check")) return { type: "verify", title: "验证" };
  if (node.includes("llm")) return { type: "think", title: "LLM 推理" };
  if (node.includes("tool")) return { type: "tool", title: "工具调用" };
  if (node.includes("hitl")) return { type: "verify", title: "人工审批" };
  return { type: "other", title: node };
}

function summarizeArgs(args: unknown): string {
  if (!args || typeof args !== "object") return "";
  const obj = args as Record<string, unknown>;
  const entries = Object.entries(obj).slice(0, 2);
  return entries.map(([k, v]) => {
    const val = typeof v === "string" ? (v.length > 14 ? v.slice(0, 14) + "…" : v) : JSON.stringify(v).slice(0, 14);
    return `${k}: ${val}`;
  }).join("  ·  ");
}

function buildSteps(events: TraceEvent[]): ExecStep[] {
  const steps: ExecStep[] = [];
  const runningStack = new Map<string, ExecStep[]>();
  let seq = 0;

  for (const ev of events) {
    if (ev.event === "node_start" && ev.node) {
      const { type, title } = classifyNode(ev.node);
      const step: ExecStep = { id: ev.node + "-" + (++seq), type, title, status: "running" };
      steps.push(step);
      const stack = runningStack.get(ev.node) || [];
      stack.push(step);
      runningStack.set(ev.node, stack);
    }
    if (ev.event === "node_end" && ev.node) {
      const stack = runningStack.get(ev.node);
      const step = stack?.pop();
      if (!step) continue;
      step.status = ev.status === "error" ? "failed" : "success";
      step.duration = ev.duration_ms;
      if (ev.usage) {
        step.tokens = ev.usage.total_tokens;
        step.promptTokens = ev.usage.prompt_tokens;
        step.completionTokens = ev.usage.completion_tokens;
        step.cachedTokens = ev.usage.prompt_cache_hit_tokens
          || ev.usage.prompt_tokens_details?.cached_tokens || 0;
        step.cacheHit = (step.cachedTokens || 0) > 0;
      }
      if (ev.model) step.model = ev.model;
      if (ev.tool) {
        step.type = "tool";
        step.title = ev.tool.name;
        step.toolName = ev.tool.name;
        step.toolArgs = ev.tool.args;
        if (!ev.tool.ok) step.toolError = ev.tool.error;
      }
      if (ev.error) step.error = ev.error;
      if (ev.input) step.input = ev.input;
      if (ev.output) step.output = ev.output;
      if (ev.detail?.steps) {
        step.planSteps = (ev.detail.steps as Array<{ goal?: string } | string>).map(
          (s) => typeof s === "string" ? s : (s?.goal ?? "")
        );
      }
    }
  }
  return steps;
}

function fmtDur(ms?: number): string {
  if (ms == null) return "";
  if (ms < 1000) return `${ms.toFixed(0)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

/* ================= 耗时瀑布图 ================= */
function WaterfallView({ steps, onSelect }: { steps: ExecStep[]; onSelect: (id: string) => void }) {
  const maxDur = Math.max(...steps.map((s) => s.duration ?? 0), 1);
  const completed = steps.filter((s) => s.duration != null);

  return (
    <div style={{ padding: "8px 4px" }}>
      {/* 瀑布图统计 */}
      <div style={{
        display: "flex", gap: 12, padding: "8px 12px", marginBottom: 12,
        background: "var(--bg-secondary, #f9fafb)", borderRadius: 8, fontSize: 12, flexWrap: "wrap",
      }}>
        <span>📊 <b>{completed.length}</b> 步已完成</span>
        <span>⏱ 总耗时 <b>{fmtDur(completed.reduce((s, x) => s + (x.duration ?? 0), 0))}</b></span>
        <span>🐢 最慢 <b>{completed.length > 0 ? fmtDur(Math.max(...completed.map((s) => s.duration ?? 0))) : "-"}</b></span>
        <span>⚡ 最快 <b>{completed.length > 0 ? fmtDur(Math.min(...completed.map((s) => s.duration ?? 0))) : "-"}</b></span>
      </div>

      {/* 瀑布条 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        {steps.map((step) => {
          const color = TYPE_COLORS[step.type] ?? TYPE_COLORS.other;
          const dur = step.duration ?? 0;
          const pct = Math.max((dur / maxDur) * 100, step.status === "running" ? 30 : 2);
          return (
            <div
              key={step.id}
              onClick={() => onSelect(step.id)}
              style={{
                display: "flex", alignItems: "center", gap: 8, padding: "4px 6px",
                borderRadius: 4, cursor: "pointer", transition: "background 0.15s",
              }}
              onMouseEnter={(e) => (e.currentTarget.style.background = "var(--bg-secondary, #f3f4f6)")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "transparent")}
            >
              <span style={{ fontSize: 14, width: 20, textAlign: "center", flexShrink: 0 }}>{color.icon}</span>
              <span style={{
                fontSize: 12, fontWeight: 500, width: 100, overflow: "hidden",
                textOverflow: "ellipsis", whiteSpace: "nowrap", flexShrink: 0,
              }} title={step.title}>
                {step.title}
              </span>
              <div style={{ flex: 1, height: 18, background: "var(--surface-hover)", borderRadius: 4, overflow: "hidden", position: "relative" }}>
                <div
                  style={{
                    height: "100%", width: `${pct}%`,
                    background: step.status === "running"
                      ? `linear-gradient(90deg, ${color.bar}80, ${color.bar})`
                      : step.status === "failed" ? "var(--danger)" : color.bar,
                    borderRadius: 4, transition: "width 0.3s",
                    animation: step.status === "running" ? "fp-pulse 1.5s ease-in-out infinite" : undefined,
                  }}
                />
                {step.status === "running" && (
                  <span style={{ position: "absolute", left: 8, top: "50%", transform: "translateY(-50%)", fontSize: 10, color: "var(--on-accent)", fontWeight: 600 }}>
                    执行中…
                  </span>
                )}
              </div>
              <span style={{ fontSize: 11, opacity: 0.7, width: 50, textAlign: "right", flexShrink: 0, fontVariantNumeric: "tabular-nums" }}>
                {step.duration != null ? fmtDur(step.duration) : step.status === "running" ? "…" : "-"}
              </span>
              <span style={{ width: 16, textAlign: "center", flexShrink: 0 }}>
                {step.status === "success" && <span style={{ color: "var(--success)", fontSize: 12 }}>✓</span>}
                {step.status === "failed" && <span style={{ color: "var(--danger)", fontSize: 12 }}>✗</span>}
              </span>
            </div>
          );
        })}
      </div>

      <style>{`
        @keyframes fp-pulse {
          0%, 100% { opacity: 1; }
          50% { opacity: 0.6; }
        }
      `}</style>
    </div>
  );
}

/* ================= 主组件 ================= */
export default function FlowPanel() {
  const { events, loading } = useTrace();
  // 权威运行态：以引擎 busy（成功/停止/中断/异常都会复位）为准，而非仅靠事件配对
  const busy = useConsole((s) => s.busy);
  const busyThread = useConsole((s) => s.busyThread);
  const activeThread = useConsole((s) => s.active);
  const engineRunning = busy && busyThread === activeThread;
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [view, setView] = useState<"timeline" | "waterfall">("timeline");
  const [typeFilter, setTypeFilter] = useState<string | null>(null);
  const [showFinished, setShowFinished] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const prevCount = useRef(0);

  const allSteps = useMemo(() => {
    const built = buildSteps(events);
    // 引擎已不在跑：把缺 node_end、仍卡在 running 的步骤收尾（结束事件丢失/被停止的场景），
    // 不再永久显示"执行中"。真有失败步骤会保留 failed。
    if (!engineRunning) {
      for (const st of built) if (st.status === "running") st.status = "success";
    }
    return built;
  }, [events, engineRunning]);
  const steps = useMemo(() => typeFilter ? allSteps.filter((s) => s.type === typeFilter) : allSteps, [allSteps, typeFilter]);
  const runningStep = steps.find((s) => s.status === "running");
  // Codex 工作块分组：已完成块（默认折叠成组）/ 正在执行块（常驻可见）
  const finishedSteps = steps.filter((s) => s.status !== "running");
  const runningSteps = steps.filter((s) => s.status === "running");
  const visibleTimeline = [
    ...(showFinished ? finishedSteps : []),
    ...runningSteps,
  ];
  const finishedDur = finishedSteps.reduce((sum, s) => sum + (s.duration ?? 0), 0);
  const failedCount = steps.filter((s) => s.status === "failed").length;
  const toolCount = allSteps.filter((s) => s.type === "tool").length;

  const totalTokens = allSteps.reduce((sum, s) => sum + (s.tokens ?? 0), 0);
  const totalDuration = allSteps.reduce((sum, s) => sum + (s.duration ?? 0), 0);

  const cacheHitTok = allSteps.reduce((sum, s) => sum + (s.cachedTokens ?? 0), 0);
  const cachePromptTok = allSteps
    .filter((s) => s.type === "think")
    .reduce((sum, s) => sum + (s.promptTokens ?? 0), 0);
  const cacheRate = cachePromptTok > 0 ? Math.round((cacheHitTok / cachePromptTok) * 100) : 0;
  const isRunning = engineRunning;
  // Codex 行为：正在执行的工作块自动展开（实时可见），新运行块出现时切换
  useEffect(() => {
    if (runningStep) setExpandedId(runningStep.id);
  }, [runningStep?.id]);
  const isFailed = failedCount > 0 && !isRunning;

  useEffect(() => {
    if (steps.length > prevCount.current && scrollRef.current && view === "timeline") {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
    prevCount.current = steps.length;
  }, [steps.length, view]);

  if (loading && steps.length === 0) {
    return (
      <div className="fp-empty">
        <div style={{ alignSelf: "stretch" }}><Skeleton variant="list" rows={4} /></div>
      </div>
    );
  }

  if (steps.length === 0) {
    return (
      <div className="fp-empty">
        <Empty icon="✨" text="发送消息后，这里会实时展示 Agent 的执行链路" />{/*



        </div>
        */}

      </div>
    );
  }

  const handleWaterfallSelect = (id: string) => {
    setView("timeline");
    setExpandedId(id);
  };

  return (
    <div className="fp-wrap">
      {/* ===== 顶部概览 ===== */}
      <div className="fp-header">
        <div className="fp-header-left">
          <span className={"fp-header-dot" + (isRunning ? " run" : isFailed ? " err" : " ok")} />
          <span className="fp-header-status">
            {isRunning ? "执行中" : isFailed ? "失败" : "已完成"}
          </span>
        </div>
        <div className="fp-header-right">
          <span className="fp-header-metric"><b>{allSteps.length}</b>步</span>
          {toolCount > 0 && <span className="fp-header-metric"><b>{toolCount}</b>工具</span>}
          <span className="fp-header-metric"><b>{fmtDur(totalDuration)}</b></span>
          {totalTokens > 0 && <span className="fp-header-metric"><b>{totalTokens.toLocaleString()}</b>tok</span>}
        </div>
      </div>

      {/* ===== 统计仪表盘 ===== */}
      <div className="fp-stats" style={{
        display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6,
        padding: "8px 10px", borderBottom: "1px solid var(--border, #e5e7eb)",
      }}>
        <StatItem icon="⏱" label="总耗时" value={fmtDur(totalDuration) || "-"} />
        <StatItem icon="📊" label="总 Token" value={totalTokens > 0 ? totalTokens.toLocaleString() : "-"} />
        <StatItem icon="🔧" label="工具调用" value={String(toolCount)} />
        <StatItem icon="⚡" label="缓存命中" value={cachePromptTok > 0 ? `${cacheRate}%` : "-"} hint={cachePromptTok > 0 ? `${cacheHitTok}/${cachePromptTok} tok` : undefined} />
      </div>

      {/* ===== 工具栏：视图切换 + 类型筛选 ===== */}
      <div className="fp-toolbar" style={{
        display: "flex", alignItems: "center", gap: 8, padding: "6px 10px",
        borderBottom: "1px solid var(--border, #e5e7eb)", flexWrap: "wrap",
      }}>
        {/* 视图切换 */}
        <Segmented
          value={view}
          onChange={(v) => setView(v)}
          options={[{ id: "timeline", label: "时间线" }, { id: "waterfall", label: "瀑布图" }]}
        />
        {/*
          <button
            onClick={() => setView("timeline")}
            style={{
              padding: "3px 10px", fontSize: 11, borderRadius: 4, border: "none", cursor: "pointer",
              background: view === "timeline" ? "var(--bg, #fff)" : "transparent",
              fontWeight: view === "timeline" ? 600 : 400,
              boxShadow: view === "timeline" ? "0 1px 2px rgba(0,0,0,0.1)" : "none",
            }}
          >
            📋 时间线
          </button>
          <button
            onClick={() => setView("waterfall")}
            style={{
              padding: "3px 10px", fontSize: 11, borderRadius: 4, border: "none", cursor: "pointer",
              background: view === "waterfall" ? "var(--bg, #fff)" : "transparent",
              fontWeight: view === "waterfall" ? 600 : 400,
              boxShadow: view === "waterfall" ? "0 1px 2px rgba(0,0,0,0.1)" : "none",
            }}
          >
            📊 瀑布图
          </button>
        </div>

        */}
        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
          <FilterChip active={typeFilter === null} onClick={() => setTypeFilter(null)} label="全部" count={allSteps.length} />
          {(["think", "tool", "verify", "answer"] as const).map((t) => {
            const count = allSteps.filter((s) => s.type === t).length;
            if (count === 0) return null;
            return (
              <FilterChip
                key={t}
                active={typeFilter === t}
                onClick={() => setTypeFilter(typeFilter === t ? null : t)}
                label={TYPE_COLORS[t].label}
                count={count}
                color={TYPE_COLORS[t].bar}
                icon={TYPE_COLORS[t].icon}
              />
            );
          })}
        </div>
      </div>

      {/* ===== 内容区 ===== */}
      {view === "waterfall" ? (
        <WaterfallView steps={steps} onSelect={handleWaterfallSelect} />
      ) : (
        <div className="fp-timeline" ref={scrollRef}>
          {finishedSteps.length > 0 && (
            <button className="fp-finished-toggle" onClick={() => setShowFinished((v) => !v)}>
              {showFinished ? "▾" : "▸"} 已完成 {finishedSteps.length} 步 · {fmtDur(finishedDur) || "—"}
            </button>
          )}
          {visibleTimeline.map((step, i) => {
            const color = TYPE_COLORS[step.type] ?? TYPE_COLORS.other;
            const isRunning = step.status === "running";
            const isFailed = step.status === "failed";
            const isExpanded = expandedId === step.id;
            const isLast = i === visibleTimeline.length - 1;
            const subtitle = step.type === "tool"
              ? (summarizeArgs(step.toolArgs) || "工具调用")
              : step.type === "think" ? "推理" : step.type === "answer" ? "输出" : step.type === "verify" ? "校验" : "";

            return (
              <div key={step.id} className={"fp-step" + (isRunning ? " running" : "") + (isFailed ? " failed" : "")}>
                <div className="fp-step-rail">
                  <div
                    className={"fp-step-dot" + (isRunning ? " pulse" : isFailed ? " err" : " done")}
                    style={{ background: isRunning || isFailed ? undefined : color.bar, boxShadow: `0 0 8px ${color.glow}` }}
                  />
                  {!isLast && <div className="fp-step-line" style={{ background: `linear-gradient(to bottom, ${color.bar}40, transparent)` }} />}
                </div>

                <div
                  className={"fp-card" + (isExpanded ? " open" : "")}
                  style={{ borderLeftColor: color.bar }}
                  onClick={() => setExpandedId(isExpanded ? null : step.id)}
                >
                  <div className="fp-card-main">
                    <span className="fp-card-icon">{color.icon}</span>
                    <div className="fp-card-content">
                      <div className="fp-card-title">
                        {step.title}
                        {step.cacheHit && <span className="fp-card-cache" title="前缀缓存命中">⚡</span>}
                      </div>
                      <div className="fp-card-sub">
                        {subtitle && <span>{subtitle}</span>}
                        {step.duration != null && <span className="fp-card-dur">{fmtDur(step.duration)}</span>}
                        {step.tokens != null && <span>{step.tokens} tok</span>}
                        {step.model && <span className="fp-card-model">{step.model.split("/").pop()?.slice(0, 10)}</span>}
                      </div>
                    </div>
                    <div className="fp-card-state">
                      {step.status === "success" && <span className="fp-state-ok">✓</span>}
                      {step.status === "failed" && <span className="fp-state-err">✗</span>}
                      {isRunning && <span className="fp-state-spinner" />}
                    </div>
                  </div>

                  {isRunning && <div className="fp-card-progress"><div style={{ background: color.bar }} /></div>}

                  {isExpanded && (
                    <div className="fp-card-detail">
                      {step.planSteps && step.planSteps.length > 0 && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h">规划步骤</div>
                          <div className="fp-plan-list">
                            {step.planSteps.map((p, pi) => (
                              <div className="fp-plan-item" key={pi}>
                                <span className="fp-plan-no">{pi + 1}</span>
                                <span>{p}</span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                      {step.toolArgs != null && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h">参数</div>
                          <pre className="fp-detail-pre">{JSON.stringify(step.toolArgs, null, 2)}</pre>
                        </div>
                      )}
                      {step.toolError && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h err">工具错误</div>
                          <pre className="fp-detail-pre err">{step.toolError}</pre>
                        </div>
                      )}
                      {step.error && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h err">错误</div>
                          <pre className="fp-detail-pre err">{step.error}</pre>
                        </div>
                      )}
                      {step.promptTokens != null && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h">Token</div>
                          <div className="fp-token-row">
                            <span>输入 <b>{step.promptTokens}</b></span>
                            <span>输出 <b>{step.completionTokens ?? 0}</b></span>
                            <span>总计 <b>{step.tokens}</b></span>
                          </div>
                        </div>
                      )}
                      {step.input && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h">LLM 输入</div>
                          <pre className="fp-detail-pre">{step.input.length > 600 ? step.input.slice(0, 600) + "…" : step.input}</pre>
                        </div>
                      )}
                      {step.output && (
                        <div className="fp-detail-sec">
                          <div className="fp-detail-h">LLM 输出</div>
                          <pre className="fp-detail-pre">{step.output.length > 600 ? step.output.slice(0, 600) + "…" : step.output}</pre>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}

          {isRunning && (
            <div className="fp-waiting">
              <span className="fp-waiting-dots"><i /><i /><i /></span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* ================= 小组件 ================= */
function StatItem({ icon, label, value, hint }: { icon: string; label: string; value: string; hint?: string }) {
  return (
    <div style={{ textAlign: "center", padding: "2px 4px" }}>
      <div style={{ fontSize: 10, opacity: 0.5, marginBottom: 2 }}>{icon} {label}</div>
      <div style={{ fontSize: 13, fontWeight: 600, fontVariantNumeric: "tabular-nums" }} title={hint}>{value}</div>
    </div>
  );
}

function FilterChip({ active, onClick, label, count, color, icon }: {
  active: boolean; onClick: () => void; label: string; count: number; color?: string; icon?: string;
}) {
  return (
    <button
      onClick={onClick}
      style={{
        display: "flex", alignItems: "center", gap: 4, padding: "2px 8px", fontSize: 11,
        borderRadius: 10, border: "1px solid", cursor: "pointer", transition: "all 0.15s",
        background: active ? (color || "var(--accent, #3b82f6)") : "transparent",
        borderColor: active ? (color || "var(--accent, #3b82f6)") : "var(--border, #d1d5db)",
        color: active ? "#fff" : "inherit",
        opacity: active ? 1 : 0.7,
      }}
    >
      {icon && <span>{icon}</span>}
      <span>{label}</span>
      <span style={{
        fontSize: 10, padding: "0 4px", borderRadius: 8,
        background: active ? "rgba(255,255,255,0.25)" : "var(--bg-secondary, #f3f4f6)",
      }}>{count}</span>
    </button>
  );
}
