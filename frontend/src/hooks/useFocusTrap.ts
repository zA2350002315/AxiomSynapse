import { type RefObject, useEffect } from "react";

/* 焦点陷阱（a11y）：弹层打开时把 Tab 循环限制在容器内，关闭时把焦点还给触发元素。
   适用：设置弹窗 / 确认框 / 命令面板等模态。 */

const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"]),[role="button"],[role="tab"],[contenteditable="true"]';

export function useFocusTrap(
  containerRef: RefObject<HTMLElement>,
  active: boolean,
  options?: { initialFocus?: boolean },
): void {
  useEffect(() => {
    if (!active) return;
    const container = containerRef.current;
    if (!container) return;

    const previouslyFocused = document.activeElement as HTMLElement | null;

    const getFocusable = (): HTMLElement[] =>
      Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        // offsetParent 对 position:fixed 元素恒为 null，改用 getClientRects 判断是否可见
        (el) => el.getClientRects().length > 0 || el === document.activeElement,
      );

    if (options?.initialFocus !== false) {
      const items = getFocusable();
      // 优先聚焦输入框，否则第一个可聚焦元素
      const first =
        items.find((el) => el.tagName === "INPUT" || el.tagName === "TEXTAREA") ||
        items[0];
      first?.focus();
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Tab") return;
      const items = getFocusable();
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      const activeEl = document.activeElement as HTMLElement;
      if (e.shiftKey) {
        if (activeEl === first || !container.contains(activeEl)) {
          e.preventDefault();
          last.focus();
        }
      } else {
        if (activeEl === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    container.addEventListener("keydown", onKeyDown);
    return () => {
      container.removeEventListener("keydown", onKeyDown);
      // 关闭时无条件把焦点还给触发元素（弹窗内焦点可能已被移走）
      previouslyFocused?.focus();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);
}
