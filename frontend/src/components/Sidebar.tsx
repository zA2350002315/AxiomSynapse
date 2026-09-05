import { useMemo, useState } from "react";
import { useConsole } from "../store/console";
import { useUi, askConfirm } from "../store/ui";
import { hhmm } from "../lib/format";
import { sessionCost } from "../lib/costStore";
import { XiaoE, useXiaoEState } from "./XiaoE";
import type { ChatMessage, ContentPart, Session } from "../types";

/* ================= 左侧会话栏 =================
   顶部 Logo + 新建会话；搜索框；中部会话列表（置顶 + 今天/昨天/本周/更早分组、
   切换 / 重命名 / 置顶 / 删除 / 批量管理）；每条显示最后消息预览与元信息
   （消息数 · 本会话成本 · 模型）；底部设置入口。 */

type Bucket = "pinned" | "today" | "yesterday" | "week" | "older";

const BUCKET_LABEL: Record<Exclude<Bucket, "pinned">, string> = {
  today: "今天",
  yesterday: "昨天",
  week: "本周",
  older: "更早",
};

function sameDay(a: number, b: number): boolean {
  const da = new Date(a);
  const db = new Date(b);
  return (
    da.getFullYear() === db.getFullYear() &&
    da.getMonth() === db.getMonth() &&
    da.getDate() === db.getDate()
  );
}

/** 以周一为周起点，返回当天 0 点的时间戳 */
function weekStart(ts: number): number {
  const d = new Date(ts);
  d.setHours(0, 0, 0, 0);
  const day = (d.getDay() + 6) % 7;
  d.setDate(d.getDate() - day);
  return d.getTime();
}

function bucketOf(ts: number): Bucket {
  const now = Date.now();
  if (sameDay(ts, now)) return "today";
  if (sameDay(ts, now - 86_400_000)) return "yesterday";
  if (weekStart(ts) === weekStart(now)) return "week";
  return "older";
}

function msgText(c?: string | ContentPart[]): string {
  if (!c) return "";
  if (typeof c === "string") return c.trim();
  return c
    .filter((p) => p.type === "text")
    .map((p) => (p as { text: string }).text)
    .join(" ")
    .trim();
}

function previewOf(messages: ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const t = msgText(messages[i].content);
    if (t) return (messages[i].role === "user" ? "你：" : "AI：") + t;
  }
  return "（暂无消息）";
}

function fmtCost(c: number): string {
  if (c <= 0) return "¥0";
  return "¥" + (c < 1 ? c.toFixed(3) : c.toFixed(2));
}

export default function Sidebar() {
  const sessions = useConsole((s) => s.sessions);
  const active = useConsole((s) => s.active);
  const model = useConsole((s) => s.settings.model);
  const modelLabel = useConsole((s) => s.modelLabel);
  const xeState = useXiaoEState();
  const newSession = useConsole((s) => s.newSession);
  const switchSession = useConsole((s) => s.switchSession);
  const delSession = useConsole((s) => s.delSession);
  const renameSession = useConsole((s) => s.renameSession);
  const togglePin = useConsole((s) => s.togglePin);
  const batchDel = useConsole((s) => s.batchDel);
  const openSettings = useUi((s) => s.openSettings);

  const [query, setQuery] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [selectMode, setSelectMode] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const entries = useMemo(() => {
    const q = query.trim().toLowerCase();
    return Object.entries(sessions).filter(
      ([, s]) => !q || (s.title || "新会话").toLowerCase().includes(q),
    );
  }, [sessions, query]);

  const groups = useMemo(() => {
    const pinned: [string, Session][] = [];
    const byBucket: Record<string, [string, Session][]> = {
      today: [],
      yesterday: [],
      week: [],
      older: [],
    };
    for (const [id, s] of entries) {
      if (s.pinned) pinned.push([id, s]);
      else byBucket[bucketOf(s.ts)].push([id, s]);
    }
    const sortDesc = (a: [string, Session], b: [string, Session]) => b[1].ts - a[1].ts;
    pinned.sort(sortDesc);
    (Object.keys(byBucket) as string[]).forEach((k) => byBucket[k].sort(sortDesc));
    const out: [Bucket, [string, Session][]][] = [];
    if (pinned.length) out.push(["pinned", pinned]);
    (["today", "yesterday", "week", "older"] as const).forEach((k) => {
      if (byBucket[k].length) out.push([k, byBucket[k]]);
    });
    return out;
  }, [entries]);

  const startRename = (id: string, title: string) => {
    setRenaming(id);
    setEditText(title);
  };
  const commitRename = () => {
    if (renaming) {
      const t = editText.trim();
      if (t) renameSession(renaming, t);
    }
    setRenaming(null);
  };
  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  };
  const onDelete = (id: string, title: string) => {
    askConfirm(`确定删除会话「${title}」吗？`, () => delSession(id));
  };
  const doBatchDel = () => {
    const ids = [...selected];
    if (!ids.length) return;
    askConfirm(`确定删除选中的 ${ids.length} 个会话吗？`, () => {
      batchDel(ids);
      setSelected(new Set());
      setSelectMode(false);
    });
  };

  const hasSessions = entries.length > 0;
  const closeSb = useUi((s) => s.closeSb);
  const sbOpen = useUi((s) => s.sbOpen);
  // 抽屉交互收口：任何"进入某处"的动作都顺手关抽屉（桌面端该状态无副作用）
  const tap = (fn: () => void) => () => {
    fn();
    closeSb();
  };

  return (
    <aside id="sidebar" className={"panel" + (sbOpen ? " open" : "")}>
      <div className="sb-head">
        <div className="logo xe-logo">
          <XiaoE state={xeState} size={34} />
        </div>
        <div className="sb-title">
          Synapse 控制台
          <small>纯异步 Agent 引擎</small>
        </div>
        {selectMode && (
          <button
            className="sb-exit"
            title="退出批量选择"
            onClick={() => {
              setSelectMode(false);
              setSelected(new Set());
            }}
          >
            ✕
          </button>
        )}
      </div>

      <button className="btn-new" onClick={tap(() => newSession())}>
        ✦ 新会话
      </button>

      <div className="sb-search">
        <input
          className="sb-search-input"
          placeholder="搜索会话…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button
          className={"sb-selbtn" + (selectMode ? " on" : "")}
          title={selectMode ? "完成" : "批量管理"}
          onClick={() => {
            setSelectMode((m) => !m);
            setSelected(new Set());
          }}
        >
          {selectMode ? "完成" : "⊟"}
        </button>
      </div>

      <div className="session-list">
        {!hasSessions && (
          <div className="tp-empty" style={{ padding: "30px 10px" }}>
            {query.trim() ? `没找到「${query.trim()}」相关的会话` : "还没有会话，点上方「新会话」开始吧～"}
          </div>
        )}

        {groups.map(([bucket, items]) => (
          <div key={bucket} className="sb-group-wrap">
            <div className="sb-group">
              {bucket === "pinned" ? "📌 置顶" : BUCKET_LABEL[bucket as Exclude<Bucket, "pinned">]}
            </div>
            {items.map(([id, s]) => {
              const isSel = selected.has(id);
              const isRen = renaming === id;
              const title = s.title || "新会话";
              return (
                <div
                  key={id}
                  className={
                    "session" + (id === active ? " active" : "") + (selectMode && isSel ? " sel" : "")
                  }
                  onClick={() => (selectMode ? toggleSelect(id) : tap(() => switchSession(id))())}
                >
                  {selectMode ? (
                    <span className={"s-check" + (isSel ? " on" : "")}>{isSel ? "✓" : ""}</span>
                  ) : (
                    <span className="s-dot" />
                  )}
                  <div className="s-body">
                    <div className="s-row1">
                      {isRen ? (
                        <input
                          className="s-rename"
                          autoFocus
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          onBlur={commitRename}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") commitRename();
                            else if (e.key === "Escape") {
                              e.preventDefault();
                              setRenaming(null);
                            }
                          }}
                          onClick={(e) => e.stopPropagation()}
                        />
                      ) : (
                        <span className="s-name" title={title} onDoubleClick={() => startRename(id, title)}>
                          {id.startsWith("a2a-") && (
                            <span className="s-badge" title="A2A 入站会话（别的智能体发来）">🛰️</span>
                          )}
                          {title}
                        </span>
                      )}
                      {!isRen && !selectMode && <span className="s-time">{hhmm(s.ts)}</span>}
                      {!isRen && !selectMode && (
                        <>
                          <button
                            className={"s-pin-btn" + (s.pinned ? " on" : "")}
                            title={s.pinned ? "取消置顶" : "置顶"}
                            onClick={(e) => {
                              e.stopPropagation();
                              togglePin(id);
                            }}
                          >
                            {s.pinned ? "📌" : "📍"}
                          </button>
                          <button
                            className="s-ren-btn"
                            title="重命名"
                            onClick={(e) => {
                              e.stopPropagation();
                              startRename(id, title);
                            }}
                          >
                            ✎
                          </button>
                          <button
                            className="s-del"
                            title="删除会话"
                            onClick={(e) => {
                              e.stopPropagation();
                              onDelete(id, title);
                            }}
                          >
                            ✕
                          </button>
                        </>
                      )}
                    </div>
                    {!isRen && (
                      <>
                        <div className="s-preview">{previewOf(s.messages)}</div>
                        <div className="s-meta">
                          <span>{s.messages.length} 条</span>
                          <span className="s-cost">{fmtCost(sessionCost(id))}</span>
                          <span className="s-model" title="当前模型">
                            {modelLabel || model}
                          </span>
                        </div>
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        ))}
      </div>

      {selectMode && (
        <div className="sb-bulkbar">
          <span className="sb-bulk-count">已选 {selected.size}</span>
          <div className="sb-bulk-actions">
            <button
              className="btn-ghost"
              onClick={() => setSelected(new Set())}
              disabled={!selected.size}
            >
              清空
            </button>
            <button className="btn-danger" onClick={doBatchDel} disabled={!selected.size}>
              删除选中
            </button>
          </div>
        </div>
      )}

      <div className="sb-foot">
        <button className="btn-ghost" onClick={tap(openSettings)}>
          ⚙ 设置
        </button>
      </div>
    </aside>
  );
}
