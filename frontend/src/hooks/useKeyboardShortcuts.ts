import { useEffect } from "react";
import { useUi } from "../store/ui";
import { useConsole } from "../store/console";
import { useCollabStore } from "../store/collab";

/** 全局快捷键（P1）：
 *  - Ctrl/Cmd+B：切换侧栏显示 / 隐藏
 *  - Ctrl/Cmd+/：切换快捷键帮助面板
 *  - Esc：停止生成（正在生成、无弹窗、焦点不在输入框时）
 *
 *  其余快捷键（Ctrl+N 新建 / Ctrl+K 命令面板 / Ctrl+, 设置 /
 *  Ctrl+Shift+F 专注模式）已在 App.tsx 内既有 effect 中实现，此处不重复绑定。
 *  输入框聚焦时组合键仍按预期工作（如 Ctrl+Enter 发送由输入框自身处理），
 *  但单字符快捷键不存在——本 hook 只响应修饰键组合与 Esc，避免打字误触发。 */
export function useKeyboardShortcuts() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const ui = useUi.getState();
      const inField =
        (e.target as HTMLElement)?.tagName === "TEXTAREA" ||
        (e.target as HTMLElement)?.tagName === "INPUT";

      // Ctrl/Cmd + B → 切换侧栏
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "b") {
        e.preventDefault();
        ui.toggleSb();
        return;
      }
      // Ctrl/Cmd + / → 快捷键帮助
      if ((e.metaKey || e.ctrlKey) && e.key === "/") {
        e.preventDefault();
        ui.toggleShortcutsHelp();
        return;
      }
      // Esc → 停止生成。输入框内 / 有任意弹窗或抽屉打开时不拦截（由对应组件处理）
      if (e.key === "Escape") {
        if (e.defaultPrevented || e.isComposing || inField) return;
        if (
          ui.confirmMsg ||
          ui.lightboxSrc ||
          ui.dirPickerOpen ||
          ui.artifactsOpen ||
          ui.settingsOpen ||
          ui.commandPaletteOpen ||
          ui.shortcutsHelpOpen ||
          ui.executionOpen ||
          useCollabStore.getState().roomOpen
        ) return;
        const cst = useConsole.getState();
        if (cst.active && cst.busyThreads.has(cst.active)) {
          e.preventDefault();
          void cst.stop();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
