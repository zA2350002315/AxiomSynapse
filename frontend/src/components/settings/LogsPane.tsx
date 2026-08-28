import { useEffect, useMemo, useRef, useState } from "react";
import { fetchLogs, type LogEntry } from "../../lib/api";

/* ================= 运行日志 =================
   实时：SSE /api/logs/stream 推送（秒级）+ 断线自动回退轮询兜底。
   详细：引擎关键事件（[llm] token/耗时 / [tool] 成败耗时 / [planner] 决策 /
   [skill] 加载 / [memory] 注入 / [rules] 注入 / [credit] 归因）全部带标签入环，
   支持级别过滤 + 关键词搜索。 */

const MAX_SHOWN = 2000;

type LevelFilter = "all" | "error" | "warn" | "ok" | "info";

const LEVEL_ICON: Record<string, string> = {
  error: "✕",
  warn: "!",
  ok: "✓",
  info: "·",
};

export default function LogsPane() {
  const [lines, setLines] = useState<LogEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [paused, setPaused] = useState(false);
  const [stuck, setStuck] = useState(true);
  const [live, setLive] = useState(true);
  const [filter, setFilter] = useState<LevelFilter>("all");
  const [keyword, setKeyword] = useState("");
  const boxRef = useRef<HTMLDivElement>(null);
  const seqRef = useRef(0);
  const maxSeq = useRef(0); // 已见最大 seq（SSE 重连快照去重）
  const totalRef = useRef(0); // 轮询游标（SSE 连接不因 total 变化而重建）

  /* ---------- SSE 实时流 + 轮询兜底 ---------- */
  useEffect(() => {
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    let cancelled = false;

    const append = (entries: LogEntry[], newTotal: number) => {
      if (cancelled) return;
      setLines((prev) => {
        const seen = new Set(prev.map((l) => l.seq).filter((s) => s !== undefined));
        const fresh = entries.filter((e) => e.seq === undefined || !seen.has(e.seq));
        return [...prev, ...fresh].slice(-MAX_SHOWN);
      });
      totalRef.current = newTotal;
      setTotal(newTotal);
    };

    const poll = async () => {
      if (paused || cancelled) return;
      try {
        const d = await fetchLogs(totalRef.current);
        if (cancelled) return;
        setLive(true);
        if (d.total < totalRef.current) {
          const d2 = await fetchLogs();
          if (cancelled) return;
          setLines(d2.entries);
          totalRef.current = d2.total;
          setTotal(d2.total);
          maxSeq.current = Math.max(maxSeq.current, ...(d2.entries.map((e) => e.seq ?? 0)));
        } else if (d.entries.length > 0) {
          append(d.entries, d.total);
        } else {
          totalRef.current = d.total;
          setTotal(d.total);
        }
      } catch {
        if (!cancelled) setLive(false);
      }
    };

    const stopPoll = () => { if (timer) { clearInterval(timer); timer = null; } };

    const startPoll = () => {
      if (!timer) {
        timer = setInterval(() => { void poll(); }, 2500);
      }
    };

    /* SSE 主通道 */
    es = new EventSource("/api/logs/stream");
    es.onmessage = (ev) => {
      if (cancelled) return;
      try {
        const d = JSON.parse(ev.data) as LogEntry;
        if (paused) return;
        if (d.seq !== undefined && d.seq <= maxSeq.current) return; // 重连快照去重
        if (d.seq !== undefined) maxSeq.current = d.seq;
        setLive(true);
        setLines((prev) => {
          if (d.seq !== undefined && prev.some((l) => l.seq === d.seq)) return prev;
          return [...prev, d].slice(-MAX_SHOWN);
        });
      } catch { /* 忽略坏帧 */ }
    };
    es.onopen = () => { if (!cancelled) { setLive(true); stopPoll(); } };
    es.onerror = () => { if (!cancelled) { setLive(false); startPoll(); } };

    return () => {
      cancelled = true;
      es?.close();
      stopPoll();
    };
  }, [paused]);

  /* ---------- 跟随滚动 ---------- */
  useEffect(() => {
    const el = boxRef.current;
    if (el && stuck && !paused) el.scrollTop = el.scrollHeight;
  }, [lines, stuck, paused]);

  const onScroll = () => {
    const el = boxRef.current;
    if (!el) return;
    setStuck(el.scrollHeight - el.scrollTop - el.clientHeight < 60);
  };

  const clear = () => {
    setLines([]);
    totalRef.current = 0;
    setTotal(0);
    maxSeq.current = 0;
    seqRef.current++;
  };

  const copy = async () => {
    const text = filtered
      .map((l) => `${new Date(l.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })} ${l.text}`)
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      boxRef.current?.focus();
    }
  };

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return lines.filter((l) => {
      if (filter !== "all" && (l.level || "info") !== filter) return false;
      if (kw && !l.text.toLowerCase().includes(kw)) return false;
      return true;
    });
  }, [lines, filter, keyword]);

  const levelClass = (l: LogEntry) => (l.level || "info") === "error" ? "err" : (l.level || "info") === "warn" ? "warn" : (l.level || "info") === "ok" ? "ok" : "";

  const LEVELS: { id: LevelFilter; label: string }[] = [
    { id: "all", label: "全部" },
    { id: "error", label: "错误" },
    { id: "warn", label: "警告" },
    { id: "ok", label: "成功" },
    { id: "info", label: "信息" },
  ];

  return (
    <div className="set-pane logs-pane">
      <div className="logs-toolbar">
        <span className={"logs-dot " + (live ? "on" : "off")} title={live ? "SSE 实时连接" : "SSE 断开，轮询兜底"}>
          {live ? "● 实时" : "○ 轮询"}
        </span>
        <button className="w-edit" onClick={() => setPaused(!paused)}>
          {paused ? "▶ 继续" : "⏸ 暂停"}
        </button>
        <button className={"w-edit" + (stuck ? "" : " muted")} onClick={() => { setStuck(true); }}>
          ⬇ 跟随
        </button>
        <button className="w-edit" onClick={clear}>🧹 清屏</button>
        <button className="w-edit" onClick={() => void copy()}>📋 复制</button>
        <span className="logs-count">{filtered.length} 行 / 缓冲 {total}</span>
      </div>

      <div className="logs-filters">
        {LEVELS.map((lv) => (
          <button
            key={lv.id}
            className={"lv-chip" + (filter === lv.id ? " active" : "")}
            onClick={() => setFilter(lv.id)}
          >
            {lv.label}
          </button>
        ))}
        <input
          className="lv-search"
          placeholder="🔍 搜索日志…（如 llm / tool / error）"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
        />
      </div>

      <div ref={boxRef} className="logs-box" onScroll={onScroll} tabIndex={0}>
        {filtered.length === 0 && (
          <div className="tp-empty">
            {lines.length === 0
              ? "暂无日志（引擎事件会实时出现在这里：LLM 调用 / 工具执行 / 规划决策…）"
              : "没有符合过滤条件的日志"}
          </div>
        )}
        {filtered.map((l, i) => (
          <div key={l.seq ?? i} className={"log-line " + levelClass(l)}>
            <span className="log-lv">{LEVEL_ICON[l.level || "info"]}</span>
            <span className="log-ts">
              {new Date(l.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })}
            </span>
            <span className="log-text">{l.text}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
