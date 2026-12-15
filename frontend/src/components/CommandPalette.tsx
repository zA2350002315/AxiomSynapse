import { useEffect, useMemo, useRef, useState } from "react";
import { askConfirm, useUi } from "../store/ui";
import { useConsole } from "../store/console";
import { sessionsSorted } from "../store/console";
import { useFocusTrap } from "../hooks/useFocusTrap";

interface CommandItem {
  id: string;
  label: string;
  hint?: string;
  icon: string;
  group: string;
  keywords: string[];
  action: () => void;
}

export function CommandPalette() {
  const open = useUi((s) => s.commandPaletteOpen);
  const close = useUi((s) => s.closeCommandPalette);
  const openSettings = useUi((s) => s.openSettings);
  const switchTab = useUi((s) => s.switchTab);
  const setSettingsSub = useUi((s) => s.setSettingsSub);
  const setRightView = useUi((s) => s.setRightView);
  const toggleSb = useUi((s) => s.toggleSb);

  const newSession = useConsole((s) => s.newSession);
  const clearThread = useConsole((s) => s.clearThread);
  const switchSession = useConsole((s) => s.switchSession);
  const sessions = useConsole(sessionsSorted);
  const active = useConsole((s) => s.active);

  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const modalRef = useRef<HTMLDivElement>(null);
  useFocusTrap(modalRef, open, { initialFocus: false });

  useEffect(() => {
    if (open) {
      setQuery("");
      setSelected(0);
      setTimeout(() => inputRef.current?.focus(), 10);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !useUi.getState().confirmMsg) { e.preventDefault(); e.stopPropagation(); close(); }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, close]);

  useEffect(() => {
    if (!open) return;
    modalRef.current?.querySelector<HTMLElement>(".cmdk-item.selected")?.scrollIntoView({ block: "nearest" });
  }, [open, selected, query]);

  const commands = useMemo<CommandItem[]>(() => [
    { id: "new-session", label: "新建会话", icon: "💬", group: "会话", keywords: ["new", "新建", "会话", "chat"], action: () => { newSession(); close(); } },
    { id: "clear-session", label: "清空当前会话", icon: "🧹", group: "会话", keywords: ["clear", "清空", "重置"], action: () => { close(); askConfirm("确定清空当前会话的全部消息吗？", () => void clearThread()); } },
    { id: "toggle-sidebar", label: "切换侧栏", icon: "📋", group: "会话", keywords: ["sidebar", "侧栏", "会话列表"], action: () => { toggleSb(); close(); } },
    { id: "settings-model", label: "设置 → 模型", icon: "🤖", group: "设置", keywords: ["model", "模型", "配置", "api", "key"], action: () => { openSettings(); switchTab("model"); close(); } },
    { id: "settings-connectors", label: "设置 → MCP 与技能", icon: "🔌", group: "设置", keywords: ["connectors", "连接器", "mcp", "工具", "技能", "skill"], action: () => { openSettings(); switchTab("connectors"); close(); } },
    { id: "settings-memory", label: "设置 → 记忆", icon: "🧠", group: "设置", keywords: ["memory", "记忆", "偏好"], action: () => { openSettings(); switchTab("memory"); close(); } },
    { id: "settings-system", label: "设置 → 系统与日志", icon: "⚙️", group: "设置", keywords: ["system", "系统", "通用", "general", "日志", "log", "快照"], action: () => { openSettings(); switchTab("system"); close(); } },
    { id: "settings-logs", label: "设置 → 运行日志", icon: "🩺", group: "设置", keywords: ["diagnosis", "诊断", "日志", "log"], action: () => { openSettings(); switchTab("system"); setSettingsSub("logs"); close(); } },
    { id: "view-trace", label: "本轮任务 → 执行记录", icon: "🔍", group: "视图", keywords: ["trace", "轨迹", "执行"], action: () => { setRightView("trace"); close(); } },
    { id: "view-artifacts", label: "产物库", icon: "📦", group: "视图", keywords: ["artifact", "产物", "文件"], action: () => { setRightView("artifacts"); close(); } },
    { id: "view-dock", label: "切换右侧同级工作台（Ctrl+\\）", icon: "🧩", group: "视图", keywords: ["dock", "工作台", "右侧", "分栏", "file", "terminal", "browser"], action: () => { useUi.getState().toggleDock(); close(); } },
    { id: "view-programs", label: "程序库（自动复用流程）", icon: "⚡", group: "视图", keywords: ["program", "程序", "复用", "流程"], action: () => { useUi.getState().openPrograms(); close(); } },
  ], [newSession, clearThread, toggleSb, openSettings, switchTab, setSettingsSub, setRightView, close]);

  const sessionItems = useMemo<CommandItem[]>(() =>
    sessions
      .filter(([id]) => id !== active)
      .slice(0, 20)
      .map(([id, s]) => ({
        id: `session-${id}`,
        label: s.title || "未命名会话",
        hint: `${s.messages?.length ?? 0} 条消息`,
        icon: "💬",
        group: "历史会话",
        keywords: [s.title || "", id],
        action: () => { switchSession(id); close(); },
      })),
    [sessions, active, switchSession, close]
  );

  const allItems = useMemo(() => [...commands, ...sessionItems], [commands, sessionItems]);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return allItems;
    return allItems.filter((item) =>
      item.label.toLowerCase().includes(q) ||
      item.keywords.some((k) => k.toLowerCase().includes(q))
    );
  }, [allItems, query]);

  const grouped = useMemo(() => {
    const groups: Record<string, CommandItem[]> = {};
    for (const item of filtered) {
      if (!groups[item.group]) groups[item.group] = [];
      groups[item.group].push(item);
    }
    return Object.entries(groups);
  }, [filtered]);

  const flatList = useMemo(() => filtered, [filtered]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelected((s) => Math.min(s + 1, flatList.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelected((s) => Math.max(s - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const item = flatList[selected];
      if (item) item.action();
    }
  };

  if (!open) return null;

  let idx = 0;

  return (
    <div className="cmdk-overlay" onClick={close}>
      <div className="cmdk-modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="命令面板" onClick={(e) => e.stopPropagation()}>
        <div className="cmdk-input-wrap">
          <span className="cmdk-search-icon">🔍</span>
          <input
            ref={inputRef}
            className="cmdk-input"
            aria-label="搜索命令或会话"
            placeholder="搜索命令或会话…"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setSelected(0); }}
            onKeyDown={onKeyDown}
          />
          <kbd className="cmdk-kbd">Esc</kbd>
        </div>
        <div className="cmdk-list" aria-live="polite" aria-label="搜索结果">
          {grouped.length === 0 && (
            <div className="cmdk-empty">没有匹配的命令</div>
          )}
          {grouped.map(([group, items]) => (
            <div key={group} className="cmdk-group">
              <div className="cmdk-group-label">{group}</div>
              {items.map((item) => {
                const isSelected = idx === selected;
                const curIdx = idx;
                idx++;
                return (
                  <div
                    key={item.id}
                    className={"cmdk-item" + (isSelected ? " selected" : "")}
                    onMouseEnter={() => setSelected(curIdx)}
                    onClick={() => item.action()}
                  >
                    <span className="cmdk-item-icon">{item.icon}</span>
                    <span className="cmdk-item-label">{item.label}</span>
                    {item.hint && <span className="cmdk-item-hint">{item.hint}</span>}
                  </div>
                );
              })}
            </div>
          ))}
        </div>
        <div className="cmdk-footer">
          <span><kbd>↑↓</kbd> 选择</span>
          <span><kbd>Enter</kbd> 执行</span>
          <span><kbd>Esc</kbd> 关闭</span>
        </div>
      </div>
    </div>
  );
}
