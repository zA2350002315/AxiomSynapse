import { useState, useRef, useEffect } from "react";
import { MoreHorizontal } from "lucide-react";
import { Button } from "../ui";
import { XIAOE_STATE_LABEL } from "../XiaoE";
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

  const fmtTok = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
  const pct = ctxStats?.usage_pct ?? 0;
  const ctxLevel = pct >= 90 ? "hot" : pct >= 70 ? "warm" : pct >= 40 ? "cool" : "ok";
  const ctxTitle = ctxStats
    ? `上下文用量：${ctxStats.current_tokens.toLocaleString()} / ${ctxStats.budget.toLocaleString()} token（${pct}%）`
    : "上下文用量";

  const [showCompress, setShowCompress] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const popoverRef = useRef<HTMLDivElement>(null);
  const moreRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!showCompress && !moreOpen) return;
    const handler = (e: MouseEvent) => {
      if (showCompress && popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setShowCompress(false);
      }
      if (moreOpen && moreRef.current && !moreRef.current.contains(e.target as Node)) {
        setMoreOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [showCompress, moreOpen]);

  const history = ctxStats?.compress_history ?? [];
  const showActiveDot = xeState !== "idle";

  return (
    <div className="chat-top chat-top-minimal" data-agent-state={xeState}>
      <div className="chat-title">
        <Button variant="ghost" size="icon" icon={<Menu />} onClick={onToggleSb} title="侧边栏" />
        <div className="chat-title-txt">
          <div className="chat-title-name">{title}</div>
          {showActiveDot && (
            <span className={"chat-status-chip" + (xeState === "error" ? " err" : "")}>
              <i />
              {XIAOE_STATE_LABEL[xeState]}
            </span>
          )}
        </div>
      </div>

      <div className="chat-top-actions">
        {busyTitle && (
          <button
            className="busy-pill"
            onClick={onJumpToBusy}
            title={`点击跳回「${busyTitle}」查看生成进度`}
          >
            <span className="busy-dot" />
            {busyTitle}
          </button>
        )}

        {ctxStats && ctxStats.current_tokens > 0 && (
          <div className="ctx-bar-wrap" ref={popoverRef}>
            <div className={"ctx-bar " + ctxLevel} title={ctxTitle}>
              <HardDrive size={11} />
              <span className="ctx-bar-text">{pct}%</span>
              {ctxStats.near_budget && (
                <span className="ctx-bar-warn" title="接近预算上限">
                  <AlertTriangle size={11} />
                </span>
              )}
              {ctxStats.compress_count > 0 && (
                <button
                  className="ctx-bar-compress"
                  aria-expanded={showCompress}
                  onClick={(e) => { e.stopPropagation(); setShowCompress((v) => !v); }}
                >
                  {ctxStats.compress_count}
                  <ChevronDown size={9} />
                </button>
              )}
            </div>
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
                    {history.slice().reverse().slice(0, 10).map((h, i) => (
                      <div key={i} className="ctx-compress-item">
                        <div className="ctx-compress-item-detail">
                          {fmtTok(h.before_tokens)} → {fmtTok(h.after_tokens)} tok
                        </div>
                      </div>
                    ))}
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
                ? `累计消耗 ${cost.tok.toLocaleString()} tok · 缓存命中 ${cost.pct}%`
                : `累计消耗 ${cost.tok.toLocaleString()} tok`
            }
          >
            <Zap size={11} /> {fmtTok(cost.tok)}
            {cost.pct != null && <> · <Database size={11} /> {cost.pct}%</>}
          </span>
        )}

        <Button variant="ghost" size="icon" icon={<Search />} onClick={openCommandPalette} title="命令面板（Ctrl+K）" />
        <Button
          variant="ghost"
          size="icon"
          icon={<Layers />}
          onClick={toggleDock}
          title="工作台（Ctrl+\）"
          ariaExpanded={dockOpen}
          className={dockOpen ? "dock-toggle-btn active" : "dock-toggle-btn"}
        />
        <Button
          variant="ghost"
          size="icon"
          icon={theme === "dark" ? <Moon /> : <Sun />}
          onClick={onToggleTheme}
          title={theme === "dark" ? "切换到亮色" : "切换到暗色"}
        />

        <div className="chat-more-wrap" ref={moreRef}>
          <Button
            variant="ghost"
            size="icon"
            icon={<MoreHorizontal size={16} />}
            onClick={() => setMoreOpen((v) => !v)}
            title="更多操作"
            ariaExpanded={moreOpen}
          />
          {moreOpen && (
            <div className="chat-more-menu" role="menu">
              <button
                type="button"
                role="menuitem"
                disabled={!canClear}
                onClick={() => { setExecutionOpen(!executionOpen); setMoreOpen(false); }}
              >
                <ListTodo size={14} /> <span>{executionOpen ? "收起任务详情" : "本轮任务详情"}</span>
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => { onToggleLog?.(); setMoreOpen(false); }}
              >
                <Terminal size={14} /> <span>运行日志</span>
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!canClear}
                onClick={() => { onExport?.(); setMoreOpen(false); }}
              >
                <Download size={14} /> <span>导出 Markdown</span>
              </button>
              <div className="chat-more-sep" />
              <button
                type="button"
                role="menuitem"
                className="danger"
                disabled={!canClear}
                onClick={() => { onClear(); setMoreOpen(false); }}
              >
                <Trash2 size={14} /> <span>清空当前会话</span>
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
