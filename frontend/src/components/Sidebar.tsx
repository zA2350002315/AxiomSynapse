import { useCallback, useMemo, useState, useEffect } from "react";
import { useConsole } from "../store/console";
import { useUi, askConfirm } from "../store/ui";
import { XiaoE, useXiaoEState } from "./XiaoE";
import { Button, Empty } from "./ui";
import { Plus, X, Pin, Settings, Archive, Network, Trash2, ICON_SIZE_SM } from "../lib/icons";
import type { Session } from "../types";
import { SessionItemMemo as SessionItem } from "./sidebar/SessionItem";
import { collabV2Api } from "../lib/collabV2Api";
import { useCollabStore } from "../store/collab";
import { SearchBar } from "./sidebar/SearchBar";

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
  const setSessionTag = useConsole((s) => s.setSessionTag);
  const batchDel = useConsole((s) => s.batchDel);
  const openSettings = useUi((s) => s.openSettings);
  const openArtifacts = useUi((s) => s.openArtifacts);
  const openCanvas = useUi((s) => s.openCanvas);

  const [query, setQuery] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [selectMode, setSelectMode] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [showEmpties, setShowEmpties] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const RECENT_LIMIT = 8;
  const [collabHistory, setCollabHistory] = useState<any[]>([]);
  const openCollabRoom = useCollabStore((s) => s.setRoomOpen);

  // 加载协作历史
  useEffect(() => {
    collabV2Api.listHistory().then((data: any) => {
      if (Array.isArray(data)) setCollabHistory(data.slice(0, 10));
    }).catch(() => {});
  }, []);

  const entries = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return Object.entries(sessions);
    return Object.entries(sessions).filter(([, s]) => {
      // 搜标题
      if ((s.title || "新会话").toLowerCase().includes(q)) return true;
      // 搜消息内容（最多搜最近 20 条，避免长会话卡顿）
      const msgs = s.messages ?? [];
      const recent = msgs.slice(-20);
      for (const m of recent) {
        const text = typeof m.content === "string" ? m.content : (m.content ?? []).filter((p) => p.type === "text").map((p) => (p as { text: string }).text).join(" ");
        if (text.toLowerCase().includes(q)) return true;
      }
      return false;
    });
  }, [sessions, query]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const pinned: [string, Session][] = [];
    const empties: [string, Session][] = [];
    const byBucket: Record<string, [string, Session][]> = {
      today: [],
      yesterday: [],
      week: [],
      older: [],
    };
    let nonPinnedCount = 0;
    let hiddenCount = 0;
    for (const [id, s] of entries) {
      if (s.pinned) { pinned.push([id, s]); continue; }
      if (!q && (s.messages ?? []).length === 0 && id !== active) { empties.push([id, s]); continue; }
      nonPinnedCount++;
      if (!showAll && nonPinnedCount > RECENT_LIMIT) { hiddenCount++; continue; }
      byBucket[bucketOf(s.ts)].push([id, s]);
    }
    const sortDesc = (a: [string, Session], b: [string, Session]) => b[1].ts - a[1].ts;
    pinned.sort(sortDesc);
    empties.sort(sortDesc);
    (Object.keys(byBucket) as string[]).forEach((k) => byBucket[k].sort(sortDesc));
    const out: [Bucket, [string, Session][]][] = [];
    if (pinned.length) out.push(["pinned", pinned]);
    (["today", "yesterday", "week", "older"] as const).forEach((k) => {
      if (byBucket[k].length) out.push([k, byBucket[k]]);
    });
    return { groups: out, empties, hiddenCount };
  }, [entries, active, query, showAll]);

  const startRename = (id: string, title: string) => {
    setRenaming(id);
    setEditText(title);
  };
  const commitRename = useCallback(() => {
    if (renaming) {
      const t = editText.trim();
      if (t) renameSession(renaming, t);
    }
    setRenaming(null);
  }, [renaming, editText, renameSession]);

  const cancelRename = useCallback(() => setRenaming(null), []);
  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  };
  const onDelete = useCallback((id: string, title: string) => {
    askConfirm(`确定删除会话「${title}」吗？`, () => delSession(id));
  }, [delSession]);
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
    <aside id="sidebar" className={"panel" + (sbOpen ? " open" : "")} aria-label="会话列表">
      <div className="sb-head">
        <div className="logo xe-logo">
          <XiaoE state={xeState} size={34} />
        </div>
        <div className="sb-title">
          Synapse 控制台
          <small>纯异步 Agent 引擎</small>
        </div>
        {selectMode && (
          <Button variant="ghost" size="icon" icon={<X />} title="退出批量选择"
            onClick={() => { setSelectMode(false); setSelected(new Set()); }} />
        )}
      </div>

      <Button variant="primary" icon={<Plus />} onClick={tap(() => newSession())}>新会话</Button>

      <SearchBar
        query={query}
        onQueryChange={setQuery}
        selectMode={selectMode}
        onToggleSelectMode={() => { setSelectMode((m) => !m); setSelected(new Set()); }}
      />

      <div className="session-list">
        {!hasSessions && (
          <Empty text={query.trim() ? `没找到「${query.trim()}」相关的会话` : "还没有会话，点上方「新会话」开始吧～"} />
        )}

        {groups.groups.map(([bucket, items]) => (
          <div key={bucket} className="sb-group-wrap">
            <div className="sb-group">
              {bucket === "pinned" ? <><Pin size={ICON_SIZE_SM} /> 置顶</> : BUCKET_LABEL[bucket as Exclude<Bucket, "pinned">]}
            </div>
            {items.map(([id, s]) => (
              <SessionItem
                key={id}
                id={id}
                session={s}
                active={id === active}
                selectMode={selectMode}
                selected={selected.has(id)}
                renaming={renaming === id}
                editText={editText}
                modelLabel={modelLabel}
                model={model}
                onSelect={() => toggleSelect(id)}
                onSwitch={tap(() => switchSession(id))}
                onStartRename={startRename}
                onCommitRename={commitRename}
                onEditTextChange={setEditText}
                onCancelRename={cancelRename}
                onTogglePin={togglePin}
                onDelete={onDelete}
                onSetTag={setSessionTag}
              />
            ))}
          </div>
        ))}

        {groups.empties.length > 0 && (
          <div className="sb-group-wrap">
            <button
              type="button"
              className="sb-group sb-empty-toggle"
              aria-expanded={showEmpties}
              onClick={() => setShowEmpties((v) => !v)}
              title={showEmpties ? "收起空会话" : "展开空会话"}
            >
              {showEmpties ? "▾" : "▸"} 空会话 · {groups.empties.length}
            </button>
            {showEmpties && groups.empties.map(([id, s]) => (
              <SessionItem
                key={id}
                id={id}
                session={s}
                active={id === active}
                selectMode={selectMode}
                selected={selected.has(id)}
                renaming={renaming === id}
                editText={editText}
                modelLabel={modelLabel}
                model={model}
                onSelect={() => toggleSelect(id)}
                onSwitch={tap(() => switchSession(id))}
                onStartRename={startRename}
                onCommitRename={commitRename}
                onEditTextChange={setEditText}
                onCancelRename={cancelRename}
                onTogglePin={togglePin}
                onDelete={onDelete}
                onSetTag={setSessionTag}
              />
            ))}
          </div>
        )}
      </div>

      {!showAll && (groups.hiddenCount ?? 0) > 0 && (
        <button className="sb-view-all" aria-expanded={false} onClick={() => setShowAll(true)}>
          查看全部 {groups.hiddenCount} 个会话 ▾
        </button>
      )}
      {showAll && (
        <button className="sb-view-all" aria-expanded={true} onClick={() => setShowAll(false)}>
          收起 ▴
        </button>
      )}

      {selectMode && (
        <div className="sb-bulkbar">
          <span className="sb-bulk-count">已选 {selected.size}</span>
          <div className="sb-bulk-actions">
            <Button variant="ghost" size="sm" onClick={() => setSelected(new Set())} disabled={!selected.size}>清空</Button>
            <Button variant="danger" size="sm" onClick={doBatchDel} disabled={!selected.size}>删除选中</Button>
          </div>
        </div>
      )}

      {/* 智能体协作历史 */}
      <div className="sb-group-wrap">
        <div className="sb-group">
          <span>🤝 智能体协作</span>
          <button
            className="sb-group-add"
            title="新建协作"
            aria-label="新建协作"
            onClick={(e) => { e.stopPropagation(); openCollabRoom(true); }}
          >+</button>
        </div>
        {collabHistory.length === 0 ? (
          <div style={{ padding: "8px 14px", fontSize: 12, opacity: 0.5, textAlign: "center" }}>
            暂无协作，点 + 新建
          </div>
        ) : collabHistory.map((item: any) => (
            <div
              key={item.session_id}
              className="session"
              onClick={tap(() => {
                useCollabStore.getState().setSessionId(item.session_id);
                useCollabStore.getState().setUserRequest(item.user_request || "");
                openCollabRoom(true);
              })}
            >
              <span className="s-dot" style={{ background: "var(--pink)" }} />
              <div className="s-body">
                <div className="s-row1">
                  <span className="s-name" title={item.user_request || "协作会话"}>
                    {item.user_request?.slice(0, 20) || "协作会话"}
                  </span>
                  <button
                    className="s-del"
                    title="删除协作"
                    onClick={(e) => {
                      e.stopPropagation();
                      askConfirm(`确定删除协作会话「${item.user_request?.slice(0, 20)}」吗？`, () => {
                        collabV2Api.deleteSession(item.session_id).then(() => {
                          setCollabHistory((prev) => prev.filter((h) => h.session_id !== item.session_id));
                        }).catch(() => {});
                      });
                    }}
                  >
                    <Trash2 size={ICON_SIZE_SM} />
                  </button>
                </div>
                <div className="s-meta">
                  <span>{new Date(item.created_at * 1000).toLocaleDateString()}</span>
                  <span>{item.message_count ?? 0} 条</span>
                  <span className={"task-pill " + (item.status === "running" ? "running" : item.status === "completed" ? "done" : "stopped")}>
                    {item.status === "running" ? "执行中" : item.status === "completed" ? "完成" : "已停止"}
                  </span>
                </div>
              </div>
            </div>
          ))}
        </div>
      <div className="sb-foot">
        <Button variant="ghost" icon={<Network />} onClick={tap(openCanvas)}>画布</Button>
        <Button variant="ghost" icon={<Archive />} onClick={tap(openArtifacts)}>产物库</Button>
        <Button variant="ghost" icon={<Settings />} onClick={tap(openSettings)}>设置</Button>
      </div>
    </aside>
  );
}
