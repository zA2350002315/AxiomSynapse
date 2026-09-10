import { Button } from "../ui";
import { XiaoE, XIAOE_STATE_LABEL } from "../XiaoE";
import { Menu, Trash2, Sun, Moon, Zap, Database, Download, HardDrive } from "../../lib/icons";
import type { XiaoEState } from "../XiaoE";
import type { ContextStats } from "../../lib/api";

/* 聊天顶栏：菜单按钮 + XiaoE 状态 + 会话标题 + 上下文用量进度条 + 成本水印 + 主题切换 + 清空 */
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
}: {
  title: string;
  xeState: XiaoEState;
  ctxStats?: ContextStats | null;
  cost: { tok: number; rounds: number; pct: number | null };
  theme: "light" | "dark";
  onToggleSb: () => void;
  onToggleTheme: () => void;
  onClear: () => void;
  canClear: boolean;
  busyTitle?: string | null;
  onJumpToBusy?: () => void;
  onExport?: () => void;
}) {
  const stateLabel =
    xeState === "idle" || xeState === "error"
      ? XIAOE_STATE_LABEL[xeState]
      : XIAOE_STATE_LABEL[xeState] + "…";
  const fmtTok = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

  // 上下文用量进度条颜色
  const pct = ctxStats?.usage_pct ?? 0;
  const ctxLevel = pct >= 90 ? "hot" : pct >= 70 ? "warm" : pct >= 40 ? "cool" : "ok";
  const ctxTitle = ctxStats
    ? `上下文用量：${ctxStats.current_tokens.toLocaleString()} / ${ctxStats.budget.toLocaleString()} token（${pct}%）` +
      (ctxStats.compress_count > 0 ? `\n已压缩 ${ctxStats.compress_count} 次` : "") +
      (ctxStats.last_compress ? `\n上次压缩：${ctxStats.last_compress.before_tokens.toLocaleString()}→${ctxStats.last_compress.after_tokens.toLocaleString()} token` : "")
    : "上下文用量";

  return (
    <div className="chat-top">
      <div className="chat-title">
        <Button variant="ghost" size="icon" icon={<Menu />} onClick={onToggleSb} title="会话列表" />
        <XiaoE state={xeState} size={48} />
        <div className="chat-title-txt">
          <div className="chat-title-name">{title}</div>
          <div className={"xe-state-label" + (xeState === "error" ? " err" : "")}>{stateLabel}</div>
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
            「{busyTitle}」生成中…
          </button>
        )}
        {/* 上下文用量进度条 */}
        {ctxStats && ctxStats.current_tokens > 0 && (
          <div className={"ctx-bar " + ctxLevel} title={ctxTitle}>
            <HardDrive size={12} />
            <div className="ctx-bar-track">
              <div className="ctx-bar-fill" style={{ width: `${Math.min(pct, 100)}%` }} />
            </div>
            <span className="ctx-bar-text">{pct}%</span>
            {ctxStats.compress_count > 0 && (
              <span className="ctx-bar-compress" title={`已压缩 ${ctxStats.compress_count} 次`}>
                🗜{ctxStats.compress_count}
              </span>
            )}
          </div>
        )}
        {cost.tok > 0 && (
          <span
            className="cost-pill"
            title={`本对话累计消耗：${cost.tok.toLocaleString()} tok · ${cost.rounds} 轮 LLM 调用 · 缓存命中 ${cost.pct != null ? cost.pct + "%" : "—"}`}
          >
            <Zap size={12} /> {fmtTok(cost.tok)}{cost.pct != null ? ` · ` : ""}
            {cost.pct != null ? <Database size={12} /> : null}
            {cost.pct != null ? ` ${cost.pct}%` : ""}
          </span>
        )}
        <Button variant="ghost" size="sm" icon={theme === 'dark' ? <Moon /> : <Sun />} onClick={onToggleTheme} title={theme === 'dark' ? '切换到亮色' : '切换到暗色'} />
        <Button variant="ghost" size="sm" icon={<Download />} onClick={onExport} disabled={!canClear} title="导出为 Markdown">导出</Button>
        <Button variant="ghost" size="sm" icon={<Trash2 />} onClick={onClear} disabled={!canClear} title="清空">清空</Button>
      </div>
    </div>
  );
}
