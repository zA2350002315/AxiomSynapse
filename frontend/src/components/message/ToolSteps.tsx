import { useState, useMemo } from "react";
import { Wrench, Check, X, ChevronDown, ChevronRight, Clock } from "../../lib/icons";
import { useTrace } from "../../store/trace";

interface ToolInfo {
  name: string;
  ok?: boolean;
  dur?: number;
  args?: unknown;
  error?: string;
}

/** 内联工具步骤卡片：嵌入对话流，展示本轮调用的工具及参数。
 *  - 历史消息：用 msg.tools（name/ok/dur），无 args
 *  - 当前/最新消息：从 trace store 按序匹配，补全 args/error
 *  - 每条可展开看完整参数 JSON（默认折叠，避免长参数刷屏） */
export function ToolSteps({
  tools,
  isLast = false,
}: {
  tools: ToolInfo[];
  isLast?: boolean;
}) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  // 最新消息：从 trace store 补全 args（按调用顺序对齐）
  const traceEvents = useTrace((s) => (isLast ? s.events : []));

  const enriched = useMemo(() => {
    if (!isLast || traceEvents.length === 0) return tools;
    const toolEvents = traceEvents.filter((e) => e.tool?.name);
    return tools.map((t, i) => {
      const ev = toolEvents[i];
      if (ev?.tool) {
        return { ...t, args: ev.tool.args, error: ev.tool.error };
      }
      return t;
    });
  }, [tools, isLast, traceEvents]);

  if (!enriched || enriched.length === 0) return null;

  const toggle = (i: number) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });
  };

  const formatArgs = (args: unknown): string => {
    try {
      const s = JSON.stringify(args, null, 2);
      return s.length > 2000 ? s.slice(0, 2000) + "\n…（已截断，完整参数见右侧轨迹面板）" : s;
    } catch {
      return String(args);
    }
  };

  const argsPreview = (args: unknown): string => {
    if (!args) return "";
    if (typeof args === "object") {
      const entries = Object.entries(args as Record<string, unknown>).slice(0, 3);
      return entries.map(([k, v]) => {
        const val = typeof v === "string" ? (v.length > 30 ? v.slice(0, 30) + "…" : v) : JSON.stringify(v);
        return `${k}=${val}`;
      }).join(" · ");
    }
    return String(args).slice(0, 60);
  };

  return (
    <div className="tool-steps-wrap">
      <div className="tool-steps-header">
        <Wrench size={13} />
        <span>执行步骤（{enriched.length} 个工具）</span>
      </div>
      <div className="tool-steps-list">
        {enriched.map((t, i) => {
          const isOpen = expanded.has(i);
          const preview = argsPreview(t.args);
          return (
            <div key={i} className={"tool-step-card" + (t.ok === false ? " tool-step-err" : "")}>
              <button className="tool-step-head" onClick={() => toggle(i)}>
                <span className="tool-step-idx">{i + 1}</span>
                <span className="tool-step-status">
                  {t.ok === false ? <X size={11} /> : <Check size={11} />}
                </span>
                <span className="tool-step-name">{t.name}</span>
                {t.dur !== undefined && (
                  <span className="tool-step-dur">
                    <Clock size={10} />
                    {t.dur < 1000 ? `${t.dur}ms` : `${(t.dur / 1000).toFixed(1)}s`}
                  </span>
                )}
                {!!t.args && <span className="tool-step-arrow">{isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}</span>}
              </button>
              {preview && !isOpen && <div className="tool-step-preview">{preview}</div>}
              {t.error && <div className="tool-step-error">{t.error}</div>}
              {isOpen && !!t.args && (
                <pre className="tool-step-args"><code>{formatArgs(t.args)}</code></pre>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
