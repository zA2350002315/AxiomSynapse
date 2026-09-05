import { useEffect, useMemo, useRef, useState } from "react";
import { useConsole } from "../store/console";
import { useTrace } from "../store/trace";
import { useUi, askConfirm } from "../store/ui";
import MessageBubble from "./MessageBubble";
import InputArea from "./InputArea";
import { XiaoE, useXiaoEState, XIAOE_STATE_LABEL } from "./XiaoE";
/* ================= 中间聊天区 =================
   顶栏（小E 状态 + 会话标题 + 当前模型 + 清空）、消息流（自动滚到底）、底部输入区。 */
export default function ChatArea() {
  const active = useConsole((s) => s.active);
  // 只订阅当前会话对象：其他会话更新时其引用稳定（updateSession 用 spread 保留），
  // 避免整个 sessions 变更导致 ChatArea 为无关会话也重渲染
  const session = useConsole((s) => (s.active ? s.sessions[s.active] : null));
  const clearThread = useConsole((s) => s.clearThread);
  const toggleSb = useUi((s) => s.toggleSb);
  const xeState = useXiaoEState();

  const msgs = session?.messages ?? [];
  const msgAreaRef = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const [ctx, setCtx] = useState<{ used: number; ref: number; pct: number } | null>(null);

  // 上下文水位：随消息数变化 + 每 15s 轮询（流式期间也能看到爬升）
  useEffect(() => {
    let alive = true;
    const load = () => {
      if (!active) { setCtx(null); return; }
      fetch(`/api/context?thread_id=${encodeURIComponent(active)}`)
        .then((r) => r.json())
        .then((d) => { if (alive && d && typeof d.used === "number") setCtx(d); })
        .catch(() => {});
    };
    load();
    const t = setInterval(load, 15000);
    return () => { alive = false; clearInterval(t); };
  }, [active, msgs.length]);

  const onScroll = () => {
    const el = msgAreaRef.current;
    if (!el) return;
    setShowJump(el.scrollHeight - el.scrollTop - el.clientHeight > 300);
  };
  const jumpBottom = () => {
    const el = msgAreaRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  };
  const stateLabel =
    xeState === "idle" || xeState === "error"
      ? XIAOE_STATE_LABEL[xeState]
      : XIAOE_STATE_LABEL[xeState] + "…";

  useEffect(() => {
    const el = msgAreaRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [msgs.length, active]);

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

  /* T9 成本水印：本轮 LLM 消耗（从 trace 事件流聚合，右栏收起也可见）。
     usage 由 tracer emit-once 下发（仅 llm 节点携带），聚合无重复计数。 */
  const traceEvents = useTrace((s) => s.events);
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
  }, [traceEvents]);
  const fmtTok = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

  return (
    <section id="chat" className="panel" style={{ position: "relative" }}>
      <div className="chat-top">
        <div className="chat-title">
          <button className="btn-ghost btn-menu" onClick={toggleSb} title="会话列表" aria-label="会话列表">
            ☰
          </button>
          <XiaoE state={xeState} size={48} />
          <div className="chat-title-txt">
            <div className="chat-title-name">{session?.title || "新会话"}</div>
            <div className={"xe-state-label" + (xeState === "error" ? " err" : "")}>{stateLabel}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {ctx && ctx.used > 0 && (
            <span
              className={"ctx-pill" + (ctx.pct >= 90 ? " hot" : ctx.pct >= 50 ? " warm" : "")}
              title={`上下文水位：最近一次输入 ${ctx.used.toLocaleString()} tok / 参考 ${Math.round(ctx.ref / 1000)}k（超过约 75% 会触发历史压缩）`}
            >
              📄 {ctx.pct}%
            </span>
          )}
          {cost.tok > 0 && (
            <span
              className="cost-pill"
              title={`本对话累计消耗：${cost.tok.toLocaleString()} tok · ${cost.rounds} 轮 LLM 调用 · 缓存命中 ${cost.pct != null ? cost.pct + "%" : "—"}`}
            >
              ⚡ {fmtTok(cost.tok)} tok{cost.pct != null ? ` · 🗄 ${cost.pct}%` : ""}
            </span>
          )}
          <button
            className="btn-ghost btn-sq"
            style={{ width: "auto", padding: "6px 12px" }}
            onClick={toggleTheme}
            title={theme === 'dark' ? '切换到亮色' : '切换到暗色'}
            aria-label="切换主题"
          >
            {theme === 'dark' ? '🌙' : '☀️'}
          </button>
          <button
            className="btn-ghost btn-sq"
            style={{ width: "auto", padding: "6px 14px" }}
            onClick={onClear}
            disabled={!msgs.length}
            title="清空"
          >
            🗑<span className="btn-label"> 清空</span>
          </button>
        </div>
      </div>

      <div id="msgArea" ref={msgAreaRef} onScroll={onScroll}>
        {showJump && (
          <button className="jump-bottom" onClick={jumpBottom} title="回到底部">
            ↓
          </button>
        )}
        {msgs.length === 0 && (
          <div className="hello">
            <div className="xe-hello-avatar">
              <XiaoE state={xeState} size={104} />
            </div>
            <div className="hello-bubble">
              <span className="wave">嗨～我是小E 喵～</span>
              <br />
              今天想让我帮你做点什么？✨
            </div>
            <div className="hello-sub">可以让我读写文件 · 联网查资料 · 画图 · 跑代码 · 管理记忆</div>
            <div className="hello-chips">
              {["看看当前目录里有什么", "用一句话介绍你自己", "帮我写一个 Python 小脚本", "画一张粉紫色的小猫"].map((t) => (
                <button
                  key={t}
                  className="hello-chip"
                  onClick={() => window.dispatchEvent(new CustomEvent("xe-prefill", { detail: t }))}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, i) => (
          <MessageBubble key={i} msg={m} index={i} isLast={i === msgs.length - 1} />
        ))}
      </div>

      <InputArea />
    </section>
  );
}
