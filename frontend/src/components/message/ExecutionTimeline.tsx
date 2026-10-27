import { useMemo, useState } from "react";
import { Brain, Wrench, Check, X, ChevronDown, ChevronRight, Clock } from "../../lib/icons";
import { useTrace } from "../../store/trace";
import { currentExecution } from "../../lib/execution";

/* ================= 执行过程（主流 Agent 风格） =================
   折叠态：一行摘要「🔧 搜索2·文件1  🧠 思考2段  ⏱ 3.2s」
   展开态：简洁步骤列表
   参考：Claude / ChatGPT / Claude Code / v0 的共识设计
*/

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
            preview: open ? previewArgs(t?.args ?? e.tool?.args) : "",
            detail: open ? formatArgs(t?.args ?? e.tool?.args) : "",
            ok: t?.ok ?? e.status === "ok",
            dur: t?.dur ?? e.duration_ms,
            error: t?.error ?? e.tool?.error,
          });
        } else if (e.node === "think_node" || e.node === "reasoning" || e.node === "planner") {
          if (thinkIdx < thinkArr.length) {
            const text = thinkArr[thinkIdx++];
            result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 60), detail: text });
          }
        }
      }
      while (thinkIdx < thinkArr.length) {
        const text = thinkArr[thinkIdx++];
        result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 60), detail: text });
      }
      while (toolIdx < toolArr.length) {
        const t = toolArr[toolIdx++];
        result.push({ id: `tool-${idx++}`, type: "tool", title: t?.name || "unknown", preview: open ? previewArgs(t?.args) : "", detail: open ? formatArgs(t?.args) : "", ok: t?.ok, dur: t?.dur, error: t?.error });
      }
    } else {
      for (const text of thinkArr) {
        result.push({ id: `think-${idx++}`, type: "thinking", title: "思考", preview: (text || "").slice(0, 60), detail: text });
      }
      for (const t of toolArr) {
        result.push({ id: `tool-${idx++}`, type: "tool", title: t?.name || "unknown", preview: previewArgs(t?.args), detail: formatArgs(t?.args), ok: t?.ok, dur: t?.dur, error: t?.error });
      }
    }
    return result;
  }, [thinkArr, toolArr, isLast, traceEvents, open]);

  // 摘要统计（必须在提前 return 之前，保持 hooks 调用数量一致）
  const thinkCount = steps.filter((s) => s.type === "thinking").length;
  const toolSteps = steps.filter((s) => s.type === "tool");
  const failCount = steps.filter((s) => s.ok === false).length;
  const totalDur = toolSteps.reduce((sum, s) => sum + (s.dur || 0), 0);

  // 按工具名分组统计（Claude Code 风格：搜索2·文件1）
  const toolGroups = useMemo(() => {
    const map = new Map<string, number>();
    for (const t of toolSteps) {
      const key = friendlyToolLabel(t.title);
      map.set(key, (map.get(key) || 0) + 1);
    }
    return Array.from(map.entries()).slice(0, 3);
  }, [toolSteps]);

  // streaming 但还没有任何步骤时：显示"思考中…"占位，避免空气泡
  if (steps.length === 0) {
    if (!streaming) return null;
    return (
      <div className="exec-process">
        <div className="exec-process-header" style={{ cursor: "default" }}>
          <span className="exec-process-summary">
            <span className="exec-process-live">思考中…</span>
          </span>
        </div>
      </div>
    );
  }

  const toolSummary = toolGroups.length > 0
    ? toolGroups.map(([name, count]) => count > 1 ? `${name}${count}` : name).join(" · ")
    : "";

  return (
    <div className="exec-process">
      <button className="exec-process-header" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="exec-process-summary">
          {toolSummary && <span className="exec-process-chip"><Wrench size={11} /> {toolSummary}</span>}
          {thinkCount > 0 && <span className="exec-process-chip"><Brain size={11} /> 思考{thinkCount}段</span>}
          {totalDur > 0 && !streaming && (
            <span className="exec-process-chip dur"><Clock size={10} /> {totalDur < 1000 ? `${totalDur}ms` : `${(totalDur / 1000).toFixed(1)}s`}</span>
          )}
          {failCount > 0 && <span className="exec-process-chip err"><X size={11} /> {failCount}失败</span>}

        </span>
        <span className="exec-process-toggle">
          {open ? "收起" : "过程"} {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </span>
      </button>

      {open && (
        <div className="exec-process-list">
          {steps.map((s) => {
            const isStepOpen = expandedStep === s.id;
            const hasDetail = !!(s.detail && s.detail.length > 60);
            return (
              <div key={s.id} className={"exec-proc-step" + (s.ok === false ? " err" : "") + (s.ok === undefined ? " active" : "")}>
                <div className="exec-proc-step-head">
                  <span className={"exec-proc-icon " + s.type}>
                    {s.type === "thinking" ? <Brain size={10} /> : <Wrench size={10} />}
                  </span>
                  <span className="exec-proc-name">{s.type === "tool" ? friendlyToolLabel(s.title) : "思考"}</span>
                  {s.dur !== undefined && (
                    <span className="exec-proc-dur"><Clock size={9} />{s.dur < 1000 ? `${s.dur}ms` : `${(s.dur / 1000).toFixed(1)}s`}</span>
                  )}
                  {s.ok !== undefined && (
                    <span className={"exec-proc-status " + (s.ok ? "ok" : "err")}>
                      {s.ok ? <Check size={10} /> : <X size={10} />}
                    </span>
                  )}
                  {hasDetail && (
                    <button className="exec-proc-expand" onClick={() => setExpandedStep(isStepOpen ? null : s.id)}>
                      {isStepOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                    </button>
                  )}
                </div>
                {!isStepOpen && s.preview && <div className="exec-proc-preview">{s.preview}…</div>}
                {s.error && <div className="exec-proc-error">{s.error}</div>}
                {isStepOpen && s.detail && (
                  <div className="exec-proc-detail">
                    {s.type === "thinking" ? (
                      <div className="exec-proc-thinking">{s.detail}</div>
                    ) : (
                      <pre className="exec-proc-args"><code>{s.detail}</code></pre>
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


/* 单步友好标签：scan_disk_junk → 扫描磁盘（展开列表里替代裸露的原始函数名） */
function friendlyToolLabel(name: string): string {
  const n = name.toLowerCase();
  if (n.includes("search") || n.includes("tavily") || n.includes("web") || n.includes("http")) return "联网搜索";
  if (n.includes("scan") || n.includes("disk") || n.includes("junk")) return "扫描磁盘";
  if (n.includes("read")) return "读取文件";
  if (n.includes("write") || n.includes("save")) return "写入文件";
  if (n.includes("bash") || n.includes("shell") || n.includes("cmd") || n.includes("powershell") || n.includes("exec")) return "执行命令";
  if (n.includes("edit") || n.includes("code")) return "编辑代码";
  if (n.includes("db") || n.includes("database") || n.includes("sql")) return "查询数据库";
  if (n.includes("git")) return "Git 操作";
  if (n.includes("remember") || n.includes("memory")) return "写入记忆";
  return name.replace(/[_-]+/g, " ");
}

function previewArgs(args: unknown): string {
  if (!args) return "";
  if (typeof args === "object") {
    try {
      return Object.entries(args as Record<string, unknown>)
        .slice(0, 2)
        .map(([k, v]) => `${k}=${typeof v === "string" ? (v.length > 20 ? v.slice(0, 20) + "…" : v) : JSON.stringify(v)}`)
        .join(" ");
    } catch { return String(args).slice(0, 40); }
  }
  return String(args).slice(0, 40);
}

function formatArgs(args: unknown): string {
  try {
    const s = JSON.stringify(args, null, 2);
    return s.length > 2000 ? s.slice(0, 2000) + "\n…（已截断）" : s;
  } catch { return String(args ?? ""); }
}
