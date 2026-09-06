import { Button } from "../ui";
import { XiaoE, XIAOE_STATE_LABEL } from "../XiaoE";
import { Menu, Trash2, Sun, Moon, Zap, Database, FileText, Download } from "../../lib/icons";
import type { XiaoEState } from "../XiaoE";

/* 聊天顶栏：菜单按钮 + XiaoE 状态 + 会话标题 + 上下文水位 + 成本水印 + 主题切换 + 清空 */
export function ChatTop({
  title,
  xeState,
  ctx,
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
  ctx?: { used: number; ref: number; pct: number } | null;
  cost: { tok: number; rounds: number; pct: number | null };
  theme: "light" | "dark";
  onToggleSb: () => void;
  onToggleTheme: () => void;
  onClear: () => void;
  canClear: boolean;
  /** 其他会话正在生成时的标题（非当前会话）；为 null 表示当前会话在生成或无生成 */
  busyTitle?: string | null;
  onJumpToBusy?: () => void;
  onExport?: () => void;
}) {
  const stateLabel =
    xeState === "idle" || xeState === "error"
      ? XIAOE_STATE_LABEL[xeState]
      : XIAOE_STATE_LABEL[xeState] + "…";
  const fmtTok = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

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
        {ctx && ctx.used > 0 && (
          <span
            className={"ctx-pill" + (ctx.pct >= 90 ? " hot" : ctx.pct >= 50 ? " warm" : "")}
            title={`上下文水位：最近一次输入 ${ctx.used.toLocaleString()} tok / 参考 ${Math.round(ctx.ref / 1000)}k（超过约 75% 会触发历史压缩）`}
          >
            <FileText size={12} /> {ctx.pct}%
          </span>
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
