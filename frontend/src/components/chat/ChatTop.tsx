import { useState, useRef, useEffect } from "react";
import { Button } from "../ui";
import { XiaoE, XIAOE_STATE_LABEL } from "../XiaoE";
import { Menu, Trash2, Sun, Moon, Zap, Database, Download, HardDrive, ChevronDown, AlertTriangle, Terminal, Search, ListTodo, Layers } from "../../lib/icons";
import { useUi } from "../../store/ui";
import type { XiaoEState } from "../XiaoE";
import type { ContextStats } from "../../lib/api";

export function ChatTop({
  title,
  xeState,
  ctxStats,
  cost,
  theme,
  onToggleSb,
  onToggleTheme,
  onClear,
  canClear,
  busyTitle,
  onJumpToBusy,
  onExport,
  onToggleLog,
}: {
  title: string;
  xeState: XiaoEState;
  ctxStats?: ContextStats | null;
  cost: { tok: number; rounds: number; pct: number | null; warming?: boolean };
  theme: "light" | "dark";
  onToggleSb: () => void;
  onToggleTheme: () => void;
  onClear: () => void;
  canClear: boolean;
  busyTitle?: string | null;
  onJumpToBusy?: () => void;
  onExport?: () => void;
  onToggleLog?: () => void;
}) {
  const openCommandPalette = useUi((s) => s.openCommandPalette);
  const executionOpen = useUi((s) => s.executionOpen);
  const setExecutionOpen = useUi((s) => s.setExecutionOpen);
  const dockOpen = useUi((s) => s.dockOpen);
  const toggleDock = useUi((s) => s.toggleDock);
  const stateLabel =
    xeState === "idle" ? "准备就绪" : xeState === "error"
      ? XIAOE_STATE_LABEL[xeState]
      : XIAOE_STATE_LABEL[xeState] + "…";
  const fmtTok = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

  const pct = ctxStats?.usage_pct ?? 0;
  const ctxLevel = pct >= 90 ? "hot" : pct >= 70 ? "warm" : pct >= 40 ? "cool" : "ok";
  const ctxTitle = ctxStats
    ? `上下文用量：${ctxStats.current_tokens.toLocaleString()} / ${ctxStats.budget.toLocaleString()} token（${pct}%）` +
      (ctxStats.compress_count > 0 ? `\n已压缩 ${ctxStats.compress_count} 次` : "") +
      (ctxStats.last_compress ? `\n上次压缩：${ctxStats.last_compress.before_tokens.toLocaleString()}→${ctxStats.last_compress.after_tokens.toLocaleString()} token` : "")
    : "上下文用量";

  const [showCompress, setShowCompress] = useState(false);
  const popoverRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!showCompress) return;
    const handler = (e: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setShowCompress(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [showCompress]);

  const [pulseKey, setPulseKey] = useState(0);
  const prevCompress = useRef(0);
  useEffect(() => {
    const cur = ctxStats?.compress_count ?? 0;
    if (cur > prevCompress.current && prevCompress.current > 0) {
      setPulseKey((k) => k + 1);
    }
    prevCompress.current = cur;
  }, [ctxStats?.compress_count]);

  const history = ctxStats?.compress_history ?? [];

  return (
    <div className="chat-top" data-agent-state={xeState}>
      <div className="chat-title">
        <Button variant="ghost" size="icon" icon={<Menu />} onClick={onToggleSb} title="会话列表" />
        <XiaoE state={xeState} size={48} />
        <div className="chat-title-txt">
          <div className="chat-title-name">{title}</div>
          <div className={"xe-state-label" + (xeState === "error" ? " err" : "")}>{stateLabel}</div>
        </div>
      </div>
      <div className="chat-top-actions">
        <button className="command-trigger" onClick={openCommandPalette} title="搜索命令（Ctrl+K）">
          <Search size={14} /><span>搜索命令</span><kbd>Ctrl K</kbd>
        </button>
        {busyTitle && (
          <button
            className="busy-pill"
            onClick={onJumpToBusy}
            title={`点击跳回「${busyTitle}」查看生成进度`}
          >
            <span className="busy-dot" />
            「{busyTitle}」生成中…
          </button>
        )}
        {/* 上下文用量进度条 */}
        {ctxStats && ctxStats.current_tokens > 0 && (
          <div className="ctx-bar-wrap" ref={popoverRef}>
            <div className={"ctx-bar " + ctxLevel} title={ctxTitle}>
              <HardDrive size={12} />
              <div className="ctx-bar-track">
                <div className="ctx-bar-fill" style={{ width: `${Math.min(pct, 100)}%` }} />
              </div>
              <span className="ctx-bar-text">{pct}%</span>
              {ctxStats.near_budget && (
                <span className="ctx-bar-warn" title="接近预算上限，即将触发压缩">
                  <AlertTriangle size={11} />
                </span>
              )}
              {ctxStats.compress_count > 0 && (
                <button
                  className={"ctx-bar-compress" + (pulseKey > 0 ? " pulse" : "")}
                  key={pulseKey}
                  aria-expanded={showCompress}
                  onClick={(e) => { e.stopPropagation(); setShowCompress((v) => !v); }}
                  title={`已压缩 ${ctxStats.compress_count} 次，点击查看详情`}
                >
                  🗜{ctxStats.compress_count}
                  <ChevronDown size={9} />
                </button>
              )}
            </div>
            {/* 压缩历史弹层 */}
            {showCompress && (
              <div className="ctx-compress-popover">
                <div className="ctx-compress-header">
                  <span>上下文压缩记录</span>
                  <span className="ctx-compress-count">{ctxStats.compress_count} 次</span>
                </div>
                {history.length === 0 ? (
                  <div className="ctx-compress-empty">暂无压缩记录</div>
                ) : (
                  <div className="ctx-compress-list">
                    {history.slice().reverse().slice(0, 10).map((h, i) => {
                      const saved = h.before_tokens - h.after_tokens;
                      const savedPct = h.before_tokens > 0 ? Math.round((saved / h.before_tokens) * 100) : 0;
                      return (
                        <div key={i} className="ctx-compress-item">
                          <div className="ctx-compress-item-top">
                            <span className="ctx-compress-time">
                              {new Date(h.ts * 1000).toLocaleTimeString()}
                            </span>
                            <span className="ctx-compress-saved">-{savedPct}%</span>
                          </div>
                          <div className="ctx-compress-item-bar">
                            <div className="ctx-compress-item-before" style={{ width: "100%" }} />
                            <div
                              className="ctx-compress-item-after"
                              style={{ width: `${Math.max(5, (h.after_tokens / Math.max(h.before_tokens, 1)) * 100)}%` }}
                            />
                          </div>
                          <div className="ctx-compress-item-detail">
                            {fmtTok(h.before_tokens)} → {fmtTok(h.after_tokens)} tok
                            {h.dropped_msgs > 0 && ` · 丢弃 ${h.dropped_msgs} 条`}
                            {h.summary_len > 0 && ` · 摘要 ${fmtTok(h.summary_len)} tok`}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
                {ctxStats.last_compress && (
                  <div className="ctx-compress-footer">
                    上次压缩：{fmtTok(ctxStats.last_compress.before_tokens)} → {fmtTok(ctxStats.last_compress.after_tokens)} tok
                  </div>
                )}
              </div>
            )}
          </div>
        )}
        {cost.tok > 0 && (
          <span
            className="cost-pill"
            title={
              cost.pct != null
                ? `本对话累计消耗：${cost.tok.toLocaleString()} tok · ${cost.rounds} 轮 LLM 调用 · 缓存命中 ${cost.pct}%`
                : cost.warming
                  ? `本对话累计消耗：${cost.tok.toLocaleString()} tok · 首轮冷启动已写入 Prompt 缓存，下轮起命中`
                  : `本对话累计消耗：${cost.tok.toLocaleString()} tok · ${cost.rounds} 轮 LLM 调用`
            }
          >
            <Zap size={12} /> {fmtTok(cost.tok)}
            {cost.pct != null ? (
              <> · <Database size={12} /> {cost.pct}%</>
            ) : cost.warming ? (
              <> · <Database size={12} /> 预热</>
            ) : null}
          </span>
        )}
        <Button variant="ghost" size="sm" icon={<Layers />} onClick={toggleDock} title="右侧同级工作台（Ctrl+\）" ariaExpanded={dockOpen} className={dockOpen ? "dock-toggle-btn active" : "dock-toggle-btn"}>工作台</Button>
        <Button variant="ghost" size="sm" icon={<ListTodo />} onClick={() => setExecutionOpen(!executionOpen)} title="查看本轮任务与产物" ariaExpanded={executionOpen} disabled={!canClear} className="task-panel-trigger">任务</Button>
        <Button variant="ghost" size="sm" icon={<Terminal />} onClick={onToggleLog} title="运行日志（Ctrl+`）" />
        <Button variant="ghost" size="sm" icon={theme === 'dark' ? <Moon /> : <Sun />} onClick={onToggleTheme} title={theme === 'dark' ? '切换到亮色' : '切换到暗色'} />
        <Button variant="ghost" size="sm" icon={<Download />} onClick={onExport} disabled={!canClear} title="导出为 Markdown">导出</Button>
        <Button variant="ghost" size="sm" icon={<Trash2 />} onClick={onClear} disabled={!canClear} title="清空">清空</Button>
      </div>
    </div>
  );
}
