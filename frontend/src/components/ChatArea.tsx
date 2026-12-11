import { useEffect, useMemo, useRef, useState, useDeferredValue } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useConsole, _flushSyncRetry } from "../store/console";
import { useTrace } from "../store/trace";
import { useUi, askConfirm } from "../store/ui";
import MessageBubble from "./MessageBubble";
import { EmptyState } from "./chat/EmptyState";
import InputArea from "./InputArea";
import { useXiaoEState } from "./XiaoE";
import { ArrowDown, ICON_SIZE } from "../lib/icons";
import { ChatTop } from "./chat/ChatTop";
import { TaskChatBridge } from "./chat/TaskChatBridge";
import { getContextStats, type ContextStats } from "../lib/api";
import { useConnectionStatus, onReconnected } from "../hooks/useConnectionStatus";
import { toast } from "../store/ui";
import { applyTheme } from "../lib/theme";


/* ================= 中间聊天区 =================
   顶栏（小E 状态 + 会话标题 + 当前模型 + 清空）、消息流（自动滚到底）、底部输入区。 */
export default function ChatArea() {
  const active = useConsole((s) => s.active);
  const taskThread=useRef(active);
  useEffect(()=>{
    if(taskThread.current!==active){taskThread.current=active;useUi.getState().closeTasks();}
    const messages=active ? useConsole.getState().sessions[active]?.messages : [];
    if(messages?.[messages.length-1]?.taskClarification) useUi.setState({tasksOpen:true,taskFocusId:null});
  },[active]);
  const busy = useConsole((s) => (s.active ? s.busyThreads.has(s.active) : false));
  const selectedModel = useConsole((s) => s.settings.model);
  // 「其他正在生成」的会话 id：用于切走后顶栏指示器跳回（当前会话生成中不显示）
  const otherBusyId = useConsole((s) => {
    for (const id of s.busyThreads) if (id !== s.active) return id;
    return null;
  });
  // 只订阅当前会话对象：其他会话更新时其引用稳定（updateSession 用 spread 保留），
  // 避免整个 sessions 变更导致 ChatArea 为无关会话也重渲染
  const session = useConsole((s) => (s.active ? s.sessions[s.active] : null));
  const busySessionTitle = useConsole((s) => (otherBusyId ? s.sessions[otherBusyId]?.title ?? null : null));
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
      const wasBusy = st.busyThreads.size > 0;
      // 网络恢复：先冲刷断连期间积压的同步重试，再拉服务端列表
      _flushSyncRetry();
      // 重新加载会话列表和当前会话
      void st.hydrate();
      if (st.active) {
        void useTrace.getState().loadForThread(st.active);
      }
      // 后端重启后进行中的任务已丢失，清除 busy 状态
      if (wasBusy) {
        useConsole.setState({ busyThreads: new Set<string>(), abortControllers: {} });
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

  const allMsgs = session?.messages ?? [];

  const msgAreaRef = useRef<HTMLDivElement>(null);
  const msgContentRef = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const isAtBottomRef = useRef(true);  // 用户是否在底部，用于决定是否自动滚动
  const scrollLayout = useRef({ width: 0, progress: 1, restoring: false, user: false });
  const [unreadCount, setUnreadCount] = useState(0);  // 未读新消息数

  /* ---------- 消息列表虚拟滚动 ----------
     原先把消息"分页 slice"成最近 100 条一次性全渲染（含代码高亮/图片），长会话卡顿。
     改为 @tanstack/react-virtual 只挂载视口内 ±overscan 条：
     - measureElement 实测每条高度（代码块/图片/长文本动态高度）
     - 所有消息已在内存中，无需前端分批渲染，天然保留滚动位置
     - getItemKey 用消息 id，切会话不串测量缓存 */
  const virtualizer = useVirtualizer<HTMLDivElement, HTMLDivElement>({
    count: allMsgs.length,
    getScrollElement: () => msgAreaRef.current,
    estimateSize: () => 140,
    overscan: 8,
    getItemKey: (i: number) => allMsgs[i]?.id ?? i,
    measureElement: (el: Element) => el.getBoundingClientRect().height,
  });
  // 其他会话生成中：显示可点击指示器跳回；当前会话生成中不显示（xe-state-label 已体现）
  const busyTitle = otherBusyId ? (busySessionTitle ?? "会话") : null;
  const jumpToBusy = () => { if (otherBusyId) switchSession(otherBusyId); };

  /* ---------- 会话内搜索 ---------- */
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchIdx, setSearchIdx] = useState(0);
  const searchInputRef = useRef<HTMLInputElement>(null);

  /* ---------- 上下文用量统计（按需拉取，仅生成中低频轮询，避免空闲 429） ---------- */
  const [ctxStats, setCtxStats] = useState<ContextStats | null>(null);
  useEffect(() => {
    if (!active || allMsgs.length === 0) { setCtxStats(null); return; }
    let cancelled = false;
    const fetchCtx = async () => {
      try {
        const s = await getContextStats(active, selectedModel);
        if (!cancelled) setCtxStats(s);
      } catch { /* 静默失败，不影响聊天 */ }
    };
    void fetchCtx();
    if (!busy) return () => { cancelled = true; };
    const timer = setInterval(() => {
      if (typeof document === "undefined" || !document.hidden) void fetchCtx();
    }, 10000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [active, selectedModel, allMsgs.length, busy]);

  const matches = useMemo(() => {
    if (!searchQuery.trim()) return [];
    const q = searchQuery.toLowerCase();
    return allMsgs
      .map((m, i) => ({ i, text: typeof m.content === "string" ? m.content.toLowerCase() : "" }))
      .filter((m) => m.text.includes(q))
      .map((m) => m.i);
  }, [searchQuery, allMsgs]);

  const scrollToMsg = (idx: number) => {
    // 虚拟列表中屏外消息未挂载，不能 getElementById；用 scrollToIndex 居中定位
    virtualizer.scrollToIndex(idx, { align: "center", behavior: "smooth" });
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

  /* Ctrl+F 打开搜索，Esc 关闭（排除 Ctrl+Shift+F 专注模式冲突） */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "f") {
        e.preventDefault();
        setSearchOpen(true);
        setTimeout(() => searchInputRef.current?.focus(), 50);
      }
      if (e.key === "Escape" && searchOpen) {
        e.preventDefault();
        e.stopPropagation();
        setSearchOpen(false);
        setSearchQuery("");
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [searchOpen]);



















  const prevMsgCountRef = useRef(allMsgs.length);

  // 切换会话或清空为空会话时重置未读计数、滚动位置与「回到底部」按钮
  useEffect(() => {
    setUnreadCount(0);
    setShowJump(false);
    isAtBottomRef.current = true;
    prevMsgCountRef.current = allMsgs.length;
    if (msgAreaRef.current) msgAreaRef.current.scrollTop = 0;
  }, [active]);

  useEffect(() => {
    if (allMsgs.length === 0) {
      setUnreadCount(0);
      setShowJump(false);
      isAtBottomRef.current = true;
    }
  }, [allMsgs.length]);

  const onScroll = () => {
    const el = msgAreaRef.current;
    if (!el) return;
    if (scrollLayout.current.width && scrollLayout.current.width !== el.clientWidth) { scrollLayout.current.user = false; return; }
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = distFromBottom < 50;
    if (!scrollLayout.current.restoring && (!atBottom || scrollLayout.current.user)) {
      isAtBottomRef.current = atBottom;
      scrollLayout.current.progress = el.scrollTop / Math.max(1, el.scrollHeight - el.clientHeight);
    }
    setShowJump(distFromBottom > 300);
    if (atBottom && unreadCount > 0) setUnreadCount(0);
  };
  const onUserScroll = () => { scrollLayout.current.restoring = false; scrollLayout.current.user = true; };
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
    const prevCount = prevMsgCountRef.current;
    prevMsgCountRef.current = allMsgs.length;
    if (!el || allMsgs.length === 0) return;
    // 只有用户在底部时才自动滚动；否则仅在消息数量增长时计数未读
    if (isAtBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    } else if (allMsgs.length > prevCount) {
      setUnreadCount((c) => c + (allMsgs.length - prevCount));
    }
  }, [allMsgs.length, active]);

  // Follow actual rendered height changes, rather than forcing layout for every token.
  useEffect(() => {
    const el = msgAreaRef.current;
    const content = msgContentRef.current;
    if (!el || !content) return;
    scrollLayout.current = { width: el.clientWidth, progress: 1, restoring: false, user: false };
    let settleFrame = 0;
    const observer = new ResizeObserver(() => {
      const resized = scrollLayout.current.width !== el.clientWidth;
      scrollLayout.current.width = el.clientWidth;
      if (resized) { scrollLayout.current.restoring = !isAtBottomRef.current; scrollLayout.current.user = false; }
      if (isAtBottomRef.current) el.scrollTop = el.scrollHeight;
      else if (scrollLayout.current.restoring) {
        el.scrollTop = scrollLayout.current.progress * Math.max(0, el.scrollHeight - el.clientHeight);
        cancelAnimationFrame(settleFrame);
        // Virtual rows can finish measuring one frame after the pane width changes.
        settleFrame = requestAnimationFrame(() => {
          settleFrame = requestAnimationFrame(() => { scrollLayout.current.restoring = false; });
        });
      }
    });
    observer.observe(content);
    observer.observe(el);
    return () => { observer.disconnect(); cancelAnimationFrame(settleFrame); };
  }, [active, allMsgs.length > 0]);

  // 主题切换（暗色/亮色）：持久化 localStorage，配合 index.html 防 FOUC 脚本
  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark';
    setTheme(applyTheme(next));
  };

  const onClear = () => {
    if (!allMsgs.length) return;
    askConfirm("确定清空当前会话的全部消息吗？", () => clearThread());
  };

  const onExport = () => {
    if (!allMsgs.length) return;
    const lines: string[] = [];
    lines.push(`# ${session?.title || "新会话"}`);
    lines.push("");
    lines.push(`> 导出时间：${new Date().toLocaleString("zh-CN")} · 共 ${allMsgs.length} 条消息`);
    lines.push("");
    lines.push("---");
    lines.push("");
    for (const m of allMsgs) {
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
    if (allMsgs.length === 0) return { tok: 0, rounds: 0, pct: null };
    let tok = 0, rounds = 0, hit = 0, pt = 0;
    for (const e of deferredEvents) {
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
  }, [deferredEvents, allMsgs.length]);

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
        canClear={allMsgs.length > 0}
        busyTitle={busyTitle}
        onJumpToBusy={jumpToBusy}
        onToggleLog={() => useUi.getState().toggleBottomLog()}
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
            aria-label="搜索当前会话"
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
          <button className="chat-search-btn" onClick={searchPrev} disabled={!matches.length} title="上一个" aria-label="上一个匹配">▲</button>
          <button className="chat-search-btn" onClick={searchNext} disabled={!matches.length} title="下一个" aria-label="下一个匹配">▼</button>
          <button className="chat-search-btn" onClick={() => { setSearchOpen(false); setSearchQuery(""); }} title="关闭" aria-label="关闭搜索">✕</button>
        </div>
      )}

      <div id="msgArea" ref={msgAreaRef} onScroll={onScroll} onWheel={onUserScroll} onTouchMove={onUserScroll} onPointerDown={onUserScroll}
        onKeyDownCapture={(event) => { if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) onUserScroll(); }} aria-live="polite" aria-label="消息列表">
        {allMsgs.length > 0 && (showJump || unreadCount > 0) && (
          <button className="jump-bottom" onClick={jumpBottom} title={unreadCount > 0 ? `${unreadCount} 条新消息` : "回到底部"}>
            <ArrowDown size={ICON_SIZE} />
            {unreadCount > 0 && <span className="jump-badge">{unreadCount > 99 ? "99+" : unreadCount}</span>}
          </button>
        )}
        {allMsgs.length === 0 ? (
          <EmptyState />
        ) : (
          <div
            ref={msgContentRef}
            style={{ height: virtualizer.getTotalSize(), position: "relative", width: "100%" }}
          >
            {virtualizer.getVirtualItems().map((vi: any) => {
              const m = allMsgs[vi.index];
              if (!m) return null;
              const realIndex = vi.index;
              const match = matches.includes(realIndex);
              const current = matches[searchIdx] === realIndex;
              return (
                <div
                  key={vi.key}
                  data-index={realIndex}
                  ref={virtualizer.measureElement}
                  id={"msg-" + realIndex}
                  className={
                    "msg-wrapper" +
                    (match ? " msg-match" : "") +
                    (current ? " msg-match-current" : "")
                  }
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    transform: `translateY(${vi.start}px)`,
                  }}
                >
                  <MessageBubble
                    msg={m}
                    index={realIndex}
                    isLast={realIndex === allMsgs.length - 1}
                  />
                </div>
              );
            })}
          </div>
        )}
        <TaskChatBridge key={active || "new"} />
      </div>

      {allMsgs.length > 0 && <InputArea />}
    </section>
  );
}
