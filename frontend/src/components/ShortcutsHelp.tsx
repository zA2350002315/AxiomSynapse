import { useEffect } from "react";
import { useUi } from "../store/ui";

/* 快捷键帮助面板：Ctrl+/ 唤起，列出全部全局快捷键。
 * 与命令面板同一视觉范式（遮罩 + 居中卡片），点遮罩或 Esc 关闭。 */
interface ShortcutRow {
  keys: string[];
  desc: string;
}

const SHORTCUTS: ShortcutRow[] = [
  { keys: ["Ctrl", "N"], desc: "新建会话" },
  { keys: ["Ctrl", "K"], desc: "打开命令面板（搜索命令 / 会话）" },
  { keys: ["Ctrl", ","], desc: "打开设置" },
  { keys: ["Ctrl", "B"], desc: "切换侧栏显示 / 隐藏" },
  { keys: ["Ctrl", "Enter"], desc: "发送消息（输入框聚焦时）" },
  { keys: ["Esc"], desc: "停止生成（或关闭当前弹窗）" },
  { keys: ["Ctrl", "/"], desc: "打开 / 关闭本帮助面板" },
  { keys: ["Ctrl", "Shift", "F"], desc: "切换专注模式" },
];

export function ShortcutsHelp() {
  const open = useUi((s) => s.shortcutsHelpOpen);
  const close = useUi((s) => s.closeShortcutsHelp);

  // Esc 关闭（输入框聚焦时不拦截，交由输入框自身处理）
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        const tag = (e.target as HTMLElement)?.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT") return;
        e.preventDefault();
        close();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  if (!open) return null;

  return (
    <div className="sc-overlay" onClick={close}>
      <div className="sc-modal" role="dialog" aria-modal="true" aria-label="快捷键帮助" onClick={(e) => e.stopPropagation()}>
        <div className="sc-head">
          <span>⌨️ 快捷键</span>
          <button className="sc-close" onClick={close} title="关闭">✕</button>
        </div>
        <div className="sc-list">
          {SHORTCUTS.map((row, i) => (
            <div className="sc-row" key={i}>
              <span>{row.desc}</span>
              <span className="sc-keys">
                {row.keys.map((k, j) => (
                  <kbd key={j}>{k}</kbd>
                ))}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
