import { useEffect, useRef, useState } from "react";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { XiaoE } from "./XiaoE";
import { MessageSquare, Brain, Wrench, Command, X } from "../lib/icons";

/* 首次使用引导：仅第一次访问时展示，介绍核心能力；可关闭、可"不再提示"。
   标记存 localStorage，不依赖后端。 */

const FLAG = "synapse_onboarded_v1";

const TIPS = [
  { icon: MessageSquare, title: "从目标开始", desc: "选择对话、执行或任务，描述你想完成的事。" },
  { icon: Brain, title: "连接你的模型", desc: "在设置中选择云端或本地模型，按需切换。" },
  { icon: Wrench, title: "查看过程与结果", desc: "跟踪工具调用、检查生成的文件，并在需要时继续任务。" },
  { icon: Command, title: "快捷操作", desc: "使用 Ctrl/⌘ + K 搜索命令，Ctrl + , 打开设置。" },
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
        <button className="onboard-x" onClick={() => close(false)} aria-label="关闭引导" title="关闭"><X size={18} /></button>
        <div className="onboard-head">
          <XiaoE state="idle" size={56} />
          <div className="onboard-title">欢迎使用 AxiomSynapse</div>
          <div className="onboard-sub">让小 E 帮你从想法走到结果。</div>
        </div>
        <div className="onboard-tips">
          {TIPS.map((t) => (
            <div className="onboard-tip" key={t.title}>
              <span className="onboard-tip-ic"><t.icon size={18} /></span>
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
