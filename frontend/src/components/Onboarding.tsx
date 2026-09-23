import { useEffect, useRef, useState } from "react";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { XiaoE } from "./XiaoE";

/* 首次使用引导：仅第一次访问时展示，介绍核心能力；可关闭、可"不再提示"。
   标记存 localStorage，不依赖后端。 */

const FLAG = "synapse_onboarded_v1";

const TIPS: { icon: string; title: string; desc: string }[] = [
  { icon: "💬", title: "对话 / 执行双模式", desc: "空态可在「对话 Ask」与「执行 Code」间切换，执行模式能直接读写文件、跑命令" },
  { icon: "🧠", title: "云端 + 本地模型", desc: "设置 → 模型可配置云端 API，也可接入 llama.cpp 本地 GGUF 离线推理" },
  { icon: "🧰", title: "工具与联网", desc: "内置文件/执行/磁盘扫描等工具，可经 MCP 接入 Tavily、Context7 等扩展能力" },
  { icon: "⌘", title: "快捷键", desc: "Ctrl/⌘+K 命令面板 · Ctrl+, 设置 · 双击会话可重命名" },
];

export function hasOnboarded(): boolean {
  try { return localStorage.getItem(FLAG) === "1"; } catch { return false; }
}

export default function Onboarding() {
  const [open, setOpen] = useState(() => !hasOnboarded());
  const cardRef = useRef<HTMLDivElement>(null);
  useFocusTrap(cardRef, open);

  // Esc 关闭引导
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  if (!open) return null;

  const close = (never: boolean) => {
    if (never) {
      try { localStorage.setItem(FLAG, "1"); } catch { /* ignore */ }
    }
    setOpen(false);
  };

  return (
    <div className="onboard-mask">
      <div className="onboard-card" ref={cardRef} role="dialog" aria-modal="true" aria-label="欢迎使用">
        <button className="onboard-x" onClick={() => close(false)} title="关闭">✕</button>
        <div className="onboard-head">
          <XiaoE state="idle" size={56} />
          <div className="onboard-title">欢迎使用 AxiomSynapse</div>
          <div className="onboard-sub">纯异步 Agent 引擎 · 小E 为你工作</div>
        </div>
        <div className="onboard-tips">
          {TIPS.map((t) => (
            <div className="onboard-tip" key={t.title}>
              <span className="onboard-tip-ic">{t.icon}</span>
              <div className="onboard-tip-body">
                <div className="onboard-tip-title">{t.title}</div>
                <div className="onboard-tip-desc">{t.desc}</div>
              </div>
            </div>
          ))}
        </div>
        <div className="onboard-actions">
          <button className="onboard-never" onClick={() => close(false)}>先看看</button>
          <button className="onboard-go" onClick={() => close(true)}>开始使用</button>
        </div>
      </div>
    </div>
  );
}
