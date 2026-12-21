import { useMemo, useState } from "react";
import { Check, X, ChevronDown, ChevronRight } from "../../lib/icons";
import { useTrace } from "../../store/trace";
import { currentExecution } from "../../lib/execution";

type Step = {
  id: string;
  type: "thinking" | "tool";
  title: string;
  preview: string;
  detail?: string;
  ok?: boolean;
  dur?: number;
  error?: string;
};

const EMPTY_EVENTS: never[] = [];

/**
 * Codex-style minimalist execution disclosure:
 * - Zero heavy box border or card chrome
 * - Quiet single-line muted trigger ("已思考 · 调用 3 次工具 · 4.2s ›")
 * - Expands into a clean left-rail list of tool & thinking steps
 */
export function ExecutionTimeline({
  thinking,
  tools,
  isLast = false,
  streaming = false,
}: {
  thinking?: string[] | null;
  tools?: { name: string; ok?: boolean; dur?: number; args?: unknown; error?: string }[] | null;
  isLast?: boolean;
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [expandedStep, setExpandedStep] = useState<string | null>(null);
  const traceEvents = useTrace((s) => (isLast && open ? s.events : EMPTY_EVENTS));
  const thinkArr = Array.isArray(thinking) ? thinking : [];
  const toolArr = Array.isArray(tools) ? tools : [];

  const steps = useMemo<Step[]>(() => {
    const result: Step[] = [];
    let idx = 0;

    if (isLast && traceEvents.length > 0) {
      let toolIdx = 0;
      let thinkIdx = 0;
      for (const e of currentExecution(traceEvents, useTrace.getState().activeThread || "").steps) {
        if (!e) continue;
        if (e.event === "node_end" && e.tool?.name && toolIdx < toolArr.length) {
          const t = toolArr[toolIdx++];
          result.push({
            id: `tool-${idx++}`,
            type: "tool",
            title: t?.name || e.tool.name,
            preview: previewArgs(t?.args ?? e.tool?.args),
            detail: open ? formatArgs(t?.args ?? e.tool?.args) : "",
            ok: t?.ok ?? e.status === "ok",
            dur: t?.dur ?? e.duration_ms,
            error: t?.error ?? e.tool?.error,
          });
        } else if (e.node === "think_node" || e.node === "reasoning" || e.node === "planner") {
          if (thinkIdx < thinkArr.length) {
            const text = thinkArr[thinkIdx++];
            result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 72), detail: text });
          }
        }
      }
      while (thinkIdx < thinkArr.length) {
        const text = thinkArr[thinkIdx++];
        result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 72), detail: text });
      }
      while (toolIdx < toolArr.length) {
        const t = toolArr[toolIdx++];
        result.push({ id: `tool-${idx++}`, type: "tool", title: t?.name || "unknown", preview: previewArgs(t?.args), detail: open ? formatArgs(t?.args) : "", ok: t?.ok, dur: t?.dur, error: t?.error });
      }
    } else {
      for (const text of thinkArr) {
        result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 72), detail: text });
      }
      for (const t of toolArr) {
        result.push({ id: `tool-${idx++}`, type: "tool", title: t?.name || "unknown", preview: previewArgs(t?.args), detail: formatArgs(t?.args), ok: t?.ok, dur: t?.dur, error: t?.error });
      }
    }
    return result;
  }, [thinkArr, toolArr, isLast, traceEvents, open]);

  const thinkCount = steps.filter((s) => s.type === "thinking").length;
  const toolSteps = steps.filter((s) => s.type === "tool");
  const failCount = steps.filter((s) => s.ok === false).length;
  const totalDur = toolSteps.reduce((sum, s) => sum + (s.dur || 0), 0);

  if (steps.length === 0) {
    if (!streaming) return null;
    return (
      <div className="codex-trace">
        <div className="codex-trace-live">
          <span className="codex-trace-dot" />
          <span>思考中…</span>
        </div>
      </div>
    );
  }

  const parts: string[] = [];
  if (streaming) {
    const latest = steps[steps.length - 1];
    parts.push(latest.type === "tool" ? `正在执行 ${friendlyToolLabel(latest.title)}…` : "思考中…");
  } else {
    if (thinkCount > 0) parts.push(`思考 ${thinkCount} 段`);
    if (toolSteps.length > 0) parts.push(`调用 ${toolSteps.length} 次工具`);
    if (totalDur > 0) parts.push(fmtDur(totalDur));
  }

  return (
    <div className={`codex-trace${open ? " is-open" : ""}`}>
      <button
        type="button"
        className="codex-trace-trigger"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {streaming && <span className="codex-trace-dot" />}
        <span className="codex-trace-summary">{parts.join(" · ")}</span>
        {failCount > 0 && <span className="codex-trace-fail">{failCount} 项失败</span>}
        <span className="codex-trace-chev">
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
      </button>

      {open && (
        <div className="codex-trace-rail">
          {steps.map((s) => {
            const isStepOpen = expandedStep === s.id;
            const hasDetail = !!(s.detail && s.detail.trim());
            return (
              <div key={s.id} className={`codex-trace-step${s.ok === false ? " err" : ""}`}>
                <button
                  type="button"
                  className="codex-trace-row"
                  disabled={!hasDetail}
                  onClick={() => hasDetail && setExpandedStep(isStepOpen ? null : s.id)}
                >
                  <span className={`codex-trace-st ${s.type === "thinking" ? "think" : s.ok === false ? "err" : "ok"}`}>
                    {s.type === "thinking" ? "·" : s.ok === false ? <X size={11} /> : <Check size={11} />}
                  </span>
                  <span className="codex-trace-name">
                    {s.type === "tool" ? friendlyToolLabel(s.title) : "思考"}
                  </span>
                  {!isStepOpen && s.preview && (
                    <span className="codex-trace-preview">{s.preview}</span>
                  )}
                  {s.dur !== undefined && (
                    <span className="codex-trace-dur">{fmtDur(s.dur)}</span>
                  )}
                  {hasDetail && (
                    <span className="codex-trace-row-chev">
                      {isStepOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                    </span>
                  )}
                </button>
                {s.error && <div className="codex-trace-err-line">{s.error}</div>}
                {isStepOpen && s.detail && (
                  <div className="codex-trace-detail">
                    {s.type === "thinking" ? (
                      <div className="codex-trace-thinking">{s.detail}</div>
                    ) : (
                      <pre className="codex-trace-code"><code>{s.detail}</code></pre>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function fmtDur(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

function friendlyToolLabel(name: string): string {
  const n = name.toLowerCase();
  if (n.includes("search") || n.includes("tavily") || n.includes("web") || n.includes("http")) return "联网搜索";
  if (n.includes("read")) return "读取文件";
  if (n.includes("write") || n.includes("save")) return "写入文件";
  if (n.includes("bash") || n.includes("shell") || n.includes("cmd") || n.includes("powershell") || n.includes("exec")) return "执行命令";
  if (n.includes("edit")) return "编辑代码";
  if (n.includes("glob") || n.includes("grep")) return "检索文件";
  if (n.includes("db") || n.includes("sql")) return "查询数据库";
  if (n.includes("git")) return "Git";
  if (n.includes("remember") || n.includes("memory") || n.includes("recall")) return "记忆";
  return name.replace(/[_-]+/g, " ");
}

function previewArgs(args: unknown): string {
  if (!args) return "";
  if (typeof args === "object") {
    const obj = args as Record<string, unknown>;
    const primary = obj.path ?? obj.command ?? obj.pattern ?? obj.query ?? obj.url;
    if (typeof primary === "string" && primary.trim()) {
      return primary.length > 56 ? primary.slice(0, 56) + "…" : primary;
    }
    try {
      return Object.entries(obj)
        .slice(0, 2)
        .map(([k, v]) => `${k}=${typeof v === "string" ? (v.length > 24 ? v.slice(0, 24) + "…" : v) : JSON.stringify(v)}`)
        .join(" ");
    } catch { return String(args).slice(0, 48); }
  }
  return String(args).slice(0, 48);
}

function formatArgs(args: unknown): string {
  try {
    const s = JSON.stringify(args, null, 2);
    return s.length > 2000 ? s.slice(0, 2000) + "\n…（已截断）" : s;
  } catch { return String(args ?? ""); }
}
