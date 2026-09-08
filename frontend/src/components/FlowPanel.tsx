import { useEffect, useMemo, useRef, useState } from "react";
import { useTrace } from "../store/trace";
import type { TraceEvent } from "../types";

/* ================= 精致版 Agent 执行 Trace =================
   - 浅色卡片 + 左侧彩色边条（按类型）
   - 发光时间线圆点 + 渐变连线
   - 图标化状态（✓/✗/spinner），无文字徽章
   - 简洁元信息行（耗时/token/模型）
   - 顶部概览：状态 + 3 核心指标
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

const TYPE_COLORS: Record<string, { bar: string; glow: string; icon: string }> = {
  think:  { bar: "#b48ead", glow: "rgba(180,142,173,.35)",  icon: "🧠" },
  tool:   { bar: "#7c9eff", glow: "rgba(124,158,255,.35)",  icon: "🔧" },
  verify: { bar: "#1f9d61", glow: "rgba(31,157,97,.35)",    icon: "🛡️" },
  answer: { bar: "#e07aa0", glow: "rgba(224,122,160,.4)",   icon: "💬" },
  other:  { bar: "#9b8a92", glow: "rgba(155,138,146,.3)",   icon: "⚡" },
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
  // node名 -> 运行中步骤栈（同一节点多次执行时，node_end 匹配最近一个 running）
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
        step.cacheHit = (ev.usage as Record<string, unknown>).cache_read_input_tokens != null;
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

export default function FlowPanel() {
  const { events, loading } = useTrace();
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const prevCount = useRef(0);

  const steps = useMemo(() => buildSteps(events), [events]);
  const runningStep = steps.find((s) => s.status === "running");
  const failedCount = steps.filter((s) => s.status === "failed").length;
  const toolCount = steps.filter((s) => s.type === "tool").length;
  const totalTokens = steps.reduce((sum, s) => sum + (s.tokens ?? 0), 0);
  const totalDuration = steps.reduce((sum, s) => sum + (s.duration ?? 0), 0);
  const isRunning = !!runningStep;
  const isFailed = failedCount > 0 && !isRunning;

  useEffect(() => {
    if (steps.length > prevCount.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
    prevCount.current = steps.length;
  }, [steps.length]);

  if (loading && steps.length === 0) {
    return (
      <div className="fp-empty">
        <div className="fp-loader" />
      </div>
    );
  }

  if (steps.length === 0) {
    return (
      <div className="fp-empty">
        <div className="fp-empty-graphic">
          <div className="fp-empty-orbit" />
          <div className="fp-empty-orbit fp-empty-orbit-2" />
          <span className="fp-empty-core">✨</span>
        </div>
        <div className="fp-empty-title">等待执行</div>
        <div className="fp-empty-desc">发送消息后，这里会实时展示 Agent 的执行链路</div>
      </div>
    );
  }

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
          <span className="fp-header-metric"><b>{steps.length}</b>步</span>
          {toolCount > 0 && <span className="fp-header-metric"><b>{toolCount}</b>工具</span>}
          <span className="fp-header-metric"><b>{fmtDur(totalDuration)}</b></span>
          {totalTokens > 0 && <span className="fp-header-metric"><b>{totalTokens.toLocaleString()}</b>tok</span>}
        </div>
      </div>

      {/* ===== 时间线 ===== */}
      <div className="fp-timeline" ref={scrollRef}>
        {steps.map((step, i) => {
          const color = TYPE_COLORS[step.type] ?? TYPE_COLORS.other;
          const isRunning = step.status === "running";
          const isFailed = step.status === "failed";
          const isExpanded = expandedId === step.id;
          const isLast = i === steps.length - 1;
          const subtitle = step.type === "tool"
            ? (summarizeArgs(step.toolArgs) || "工具调用")
            : step.type === "think" ? "推理" : step.type === "answer" ? "输出" : step.type === "verify" ? "校验" : "";

          return (
            <div key={step.id} className={"fp-step" + (isRunning ? " running" : "") + (isFailed ? " failed" : "")}>
              {/* 时间线 */}
              <div className="fp-step-rail">
                <div
                  className={"fp-step-dot" + (isRunning ? " pulse" : isFailed ? " err" : " done")}
                  style={{ background: isRunning || isFailed ? undefined : color.bar, boxShadow: `0 0 8px ${color.glow}` }}
                />
                {!isLast && <div className="fp-step-line" style={{ background: `linear-gradient(to bottom, ${color.bar}40, transparent)` }} />}
              </div>

              {/* 卡片 */}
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

                {/* 执行中进度条 */}
                {isRunning && <div className="fp-card-progress"><div style={{ background: color.bar }} /></div>}

                {/* 展开详情 */}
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
    </div>
  );
}
