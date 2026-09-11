import { useEffect, useLayoutEffect, useMemo, useRef, useState, useDeferredValue } from "react";
import { useConsole, _flushSyncRetry } from "../store/console";
import { useTrace } from "../store/trace";
import { useUi, askConfirm } from "../store/ui";
import { MessageList } from "./MessageList";
import InputArea from "./InputArea";
import { useXiaoEState } from "./XiaoE";
import { ArrowDown } from "../lib/icons";
import { ChatTop } from "./chat/ChatTop";
import { getContextStats, type ContextStats } from "../lib/api";
import { useConnectionStatus, onReconnected } from "../hooks/useConnectionStatus";
import { toast } from "../store/ui";


/* ================= 中间聊天区 =================
   顶栏（小E 状态 + 会话标题 + 当前模型 + 清空）、消息流（自动滚到底）、底部输入区。 */
export default function ChatArea() {
  const active = useConsole((s) => s.active);
  const busyThread = useConsole((s) => s.busyThread);
  // 只订阅当前会话对象：其他会话更新时其引用稳定（updateSession 用 spread 保留），
  // 避免整个 sessions 变更导致 ChatArea 为无关会话也重渲染
  const session = useConsole((s) => (s.active ? s.sessions[s.active] : null));
  // busyThread 对应会话标题（仅在切走后需要，用 getState 避免订阅整个 sessions）
  const busySessionTitle = useConsole((s) => (s.busyThread ? s.sessions[s.busyThread]?.title ?? null : null));
  const switchSession = useConsole((s) => s.switchSession);
  const clearThread = useConsole((s) => s.clearThread);
  const toggleSb = useUi((s) => s.toggleSb);
  const xeState = useXiaoEState();
  const { isConnected, status, reconnect } = useConnectionStatus();

  /* ---------- 后端重连恢复 ----------
     后端重启后：重新加载会话列表 + 当前会话 trace，
     清除卡住的 busy 状态，标记中断的流式输出。 */
  useEffect(() => {
    const off = onReconnected(() => {
      const st = useConsole.getState();
      const wasBusy = !!st.busyThread;
      // 网络恢复：先冲刷断连期间积压的同步重试，再拉服务端列表
      _flushSyncRetry();
      // 重新加载会话列表和当前会话
      void st.hydrate();
      if (st.active) {
        void useTrace.getState().loadForThread(st.active);
      }
      // 后端重启后进行中的任务已丢失，清除 busy 状态
      if (wasBusy) {
        useConsole.setState({ busy: false, busyThread: null, abortController: null });
        // 给当前会话最后一条 assistant 消息标记"已中断"
        if (st.active && st.sessions[st.active]) {
          const msgs = st.sessions[st.active].messages;
          const lastIdx = msgs.length - 1;
          if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
            useConsole.setState((prev: any) => ({
              sessions: {
                ...prev.sessions,
                [st.active!]: {
                  ...prev.sessions[st.active!],
                  messages: prev.sessions[st.active!].messages.map((m: any, i: number) =>
                    i === lastIdx ? { ...m, streaming: false, stopped: true } : m
                  ),
                },
              },
            }));
          }
        }
        toast("后端已重启，进行中的任务已中断");
      } else {
        toast("后端连接已恢复");
      }
    });
    return off;
  }, []);

  const [renderCount, setRenderCount] = useState(100);
  const VISIBLE_STEP = 50;

  const allMsgs = session?.messages ?? [];
  const hiddenCount = Math.max(0, allMsgs.length - renderCount);
  const msgs = hiddenCount > 0 ? allMsgs.slice(hiddenCount) : allMsgs;
  // 其他会话生成中：显示可点击指示器跳回；当前会话生成中不显示（xe-state-label 已体现）
  const busyTitle = busyThread && busyThread !== active ? (busySessionTitle ?? "会话") : null;
  const jumpToBusy = () => { if (busyThread) switchSession(busyThread); };
  const msgAreaRef = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const isAtBottomRef = useRef(true);  // 用户是否在底部，用于决定是否自动滚动
  const [unreadCount, setUnreadCount] = useState(0);  // 未读新消息数

  /* ---------- 会话内搜索 ---------- */
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchIdx, setSearchIdx] = useState(0);
  const searchInputRef = useRef<HTMLInputElement>(null);

  /* ---------- 上下文用量统计（轮询） ---------- */
  const [ctxStats, setCtxStats] = useState<ContextStats | null>(null);
  useEffect(() => {
    if (!active) { setCtxStats(null); return; }
    let cancelled = false;
    const fetchCtx = async () => {
      try {
        const s = await getContextStats(active);
        if (!cancelled) setCtxStats(s);
      } catch { /* 静默失败，不影响聊天 */ }
    };
    fetchCtx();
    const timer = setInterval(fetchCtx, 5000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [active]);

  const matches = useMemo(() => {
    if (!searchQuery.trim()) return [];
    const q = searchQuery.toLowerCase();
    return allMsgs
      .map((m, i) => ({ i, text: typeof m.content === "string" ? m.content.toLowerCase() : "" }))
      .filter((m) => m.text.includes(q))
      .map((m) => m.i);
  }, [searchQuery, allMsgs]);

  const scrollToMsg = (idx: number) => {
    const el = document.getElementById("msg-" + idx);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  const searchPrev = () => {
    if (!matches.length) return;
    const next = (searchIdx - 1 + matches.length) % matches.length;
    setSearchIdx(next);
    scrollToMsg(matches[next]);
  };
  const searchNext = () => {
    if (!matches.length) return;
    const next = (searchIdx + 1) % matches.length;
    setSearchIdx(next);
    scrollToMsg(matches[next]);
  };

  /* Ctrl+F 打开搜索，Esc 关闭 */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.key.toLowerCase() === "f") {
        e.preventDefault();
        setSearchOpen(true);
        setTimeout(() => searchInputRef.current?.focus(), 50);
      }
      if (e.key === "Escape" && searchOpen) {
        setSearchOpen(false);
        setSearchQuery("");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [searchOpen]);



















  // 切换会话时重置渲染数量、未读计数、滚动位置
  useEffect(() => {
    setRenderCount(100);
    setUnreadCount(0);
    isAtBottomRef.current = true;
  }, [active]);

  const onScroll = () => {
    const el = msgAreaRef.current;
    if (!el) return;
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = distFromBottom < 50;
    isAtBottomRef.current = atBottom;
    setShowJump(distFromBottom > 300);
    if (atBottom && unreadCount > 0) setUnreadCount(0);
    // 滚动到顶部时自动加载更多历史消息
    if (el.scrollTop < 80 && hiddenCount > 0) {
      const prevHeight = el.scrollHeight;
      const prevScroll = el.scrollTop;
      setRenderCount((c) => c + VISIBLE_STEP);
      // 加载后保持滚动位置（避免跳动）
      requestAnimationFrame(() => {
        if (msgAreaRef.current) {
          const newHeight = msgAreaRef.current.scrollHeight;
          msgAreaRef.current.scrollTop = prevScroll + (newHeight - prevHeight);
        }
      });
    }
  };
  const jumpBottom = () => {
    const el = msgAreaRef.current;
    if (el) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
      isAtBottomRef.current = true;
      setUnreadCount(0);
    }
  };

  useEffect(() => {
    const el = msgAreaRef.current;
    if (!el) return;
    // 只有用户在底部时才自动滚动；否则计数未读消息，提示用户
    if (isAtBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    } else {
      setUnreadCount((c) => c + 1);
    }
  }, [msgs.length, active]);

  // 流式输出自动跟随：patchLast 原地更新内容时 msgs.length 不变，
  // 需监听最后一条消息的内容/思考长度，在底部时逐帧滚动（useLayoutEffect 避免闪烁）
  const lastMsg = msgs[msgs.length - 1];
  const lastContentLen = lastMsg?.content?.length ?? 0;
  const lastThinkingLen = Array.isArray(lastMsg?.thinking)
    ? lastMsg.thinking.reduce((s: number, t: unknown) => s + (typeof t === "string" ? t.length : JSON.stringify(t ?? "").length), 0)
    : 0;
  const lastToolsLen = Array.isArray(lastMsg?.tools) ? lastMsg.tools.length : 0;
  useLayoutEffect(() => {
    const el = msgAreaRef.current;
    if (!el) return;
    if (isAtBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [lastContentLen, lastThinkingLen, lastToolsLen]);

  // 主题切换（暗色/亮色）：持久化 localStorage，配合 index.html 防 FOUC 脚本
  const _initTheme = document.documentElement.dataset.theme;
  const [theme, setTheme] = useState<'light' | 'dark'>(_initTheme === 'dark' ? 'dark' : 'light');
  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('synapse_theme', next); } catch {}
    setTheme(next);
  };

  const onClear = () => {
    if (!msgs.length) return;
    askConfirm("确定清空当前会话的全部消息吗？", () => clearThread());
  };

  const onExport = () => {
    if (!msgs.length) return;
    const lines: string[] = [];
    lines.push(`# ${session?.title || "新会话"}`);
    lines.push("");
    lines.push(`> 导出时间：${new Date().toLocaleString("zh-CN")} · 共 ${msgs.length} 条消息`);
    lines.push("");
    lines.push("---");
    lines.push("");
    for (const m of msgs) {
      const role = m.role === "user" ? "🐾 用户" : "🌸 小E";
      lines.push(`## ${role}`);
      lines.push("");
      const text = typeof m.content === "string" ? m.content : (m.content ?? []).filter((p) => p.type === "text").map((p) => (p as { text: string }).text).join("\n");
      if (text) lines.push(text);
      if (Array.isArray(m.tools) && m.tools.length > 0) {
        lines.push("");
        lines.push(`**工具调用（${m.tools.length} 次）：**`);
        for (const t of m.tools) {
          lines.push(`- \`${t.name}\`${t.ok ? " ✅" : " ❌"}${t.dur ? ` (${t.dur}ms)` : ""}`);
        }
      }
      if (m.step_count) lines.push(`\n*${m.step_count} 步 · ${m.skills_used?.length ? "技能：" + m.skills_used.join("、") : ""}*`);
      lines.push("");
      lines.push("---");
      lines.push("");
    }
    const md = lines.join("\n");
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${session?.title || "会话"}_${new Date().toISOString().slice(0, 10)}.md`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  /* T9 成本水印：本轮 LLM 消耗（从 trace 事件流聚合，右栏收起也可见）。
     usage 由 tracer emit-once 下发（仅 llm 节点携带），聚合无重复计数。 */
  const traceEvents = useTrace((s) => s.events);
  // 流式输出时 traceEvents 高频变化，useDeferredValue 让成本聚合在空闲时计算，不阻塞渲染
  const deferredEvents = useDeferredValue(traceEvents);
  const cost = useMemo(() => {
    let tok = 0, rounds = 0, hit = 0, pt = 0;
    for (const e of traceEvents) {
      if (e.event !== "node_end" || !e.usage) continue;
      const u = e.usage;
      const t = u.total_tokens || (u.prompt_tokens || 0) + (u.completion_tokens || 0);
      if (!t) continue;
      tok += t;
      pt += u.prompt_tokens || 0;
      hit += u.prompt_cache_hit_tokens || u.prompt_tokens_details?.cached_tokens || 0;
      if ((e.node || "").includes("llm")) rounds += 1;
    }
    return { tok, rounds, pct: pt > 0 ? Math.round((hit / pt) * 100) : null };
  }, [deferredEvents]);

  return (
    <section id="chat" className="panel" style={{ position: "relative" }} aria-label="聊天区域">
      <ChatTop
        title={session?.title || "新会话"}
        xeState={xeState}
        ctxStats={ctxStats}
        cost={cost}
        theme={theme}
        onToggleSb={toggleSb}
        onToggleTheme={toggleTheme}
        onClear={onClear}
        onExport={onExport}
        canClear={msgs.length > 0}
        busyTitle={busyTitle}
        onJumpToBusy={jumpToBusy}
      />

      {!isConnected && (
        <div className="conn-banner">
          <span className="conn-dot" />
          服务连接中断{status === "checking" ? "，正在重连…" : "，后端可能正在重启"}
          <button className="conn-retry" onClick={() => void reconnect()}>立即重连</button>
        </div>
      )}

      {searchOpen && (
        <div className="chat-search-bar">
          <input
            ref={searchInputRef}
            className="chat-search-input"
            placeholder="搜索当前会话…"
            value={searchQuery}
            onChange={(e) => { setSearchQuery(e.target.value); setSearchIdx(0); }}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.shiftKey ? searchPrev() : searchNext(); }
            }}
          />
          <span className="chat-search-count">
            {matches.length > 0 ? searchIdx + 1 + "/" + matches.length : "0/0"}
          </span>
          <button className="chat-search-btn" onClick={searchPrev} disabled={!matches.length} title="上一个">▲</button>
          <button className="chat-search-btn" onClick={searchNext} disabled={!matches.length} title="下一个">▼</button>
          <button className="chat-search-btn" onClick={() => { setSearchOpen(false); setSearchQuery(""); }} title="关闭">✕</button>
        </div>
      )}

      <div id="msgArea" ref={msgAreaRef} onScroll={onScroll}>
        {(showJump || unreadCount > 0) && (
          <button className="jump-bottom" onClick={jumpBottom} title={unreadCount > 0 ? `${unreadCount} 条新消息` : "回到底部"}>
            <ArrowDown size={14} />
            {unreadCount > 0 && <span className="jump-badge">{unreadCount > 99 ? "99+" : unreadCount}</span>}
          </button>
        )}
        <MessageList
          msgs={msgs}
          hiddenCount={hiddenCount}
          totalCount={allMsgs.length}
          xeState={xeState}
          onLoadEarlier={() => setRenderCount((c) => c + VISIBLE_STEP)}
          matchIndices={matches}
          currentMatchIdx={matches[searchIdx]}
        />
      </div>

      <InputArea />
    </section>
  );
}
