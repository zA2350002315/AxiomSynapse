import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronDown, Shield, ShieldAlert, ShieldOff } from "lucide-react";
import { saveSettings } from "../../lib/api";
import { toast, useUi } from "../../store/ui";
import type { HitlMode } from "../../types";

interface TierOption {
  mode: HitlMode;
  shortLabel: string;
  title: string;
  badge: string;
  desc: string;
  Icon: typeof Shield;
}

export const APPROVAL_TIERS: TierOption[] = [
  {
    mode: "strict",
    shortLabel: "始终审批",
    title: "始终审批",
    badge: "最安全",
    desc: "每次调用工具（读写、终端、网络）前均暂停征求确认",
    Icon: ShieldAlert,
  },
  {
    mode: "default",
    shortLabel: "默认权限",
    title: "默认权限",
    badge: "推荐",
    desc: "只读与安全操作自动放行，敏感修改或命令前请求审批",
    Icon: Shield,
  },
  {
    mode: "full",
    shortLabel: "完全控制",
    title: "完全控制",
    badge: "免审批",
    desc: "免审批直接执行全部工具与终端命令，适合受信任工作区",
    Icon: ShieldOff,
  },
];

export function ApprovalModeSelector({ compact = false }: { compact?: boolean }) {
  const hitlMode = useUi((s) => s.hitlMode);
  const setHitlMode = useUi((s) => s.setHitlMode);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();

  const current = APPROVAL_TIERS.find((t) => t.mode === hitlMode) || APPROVAL_TIERS[1];
  const CurrentIcon = current.Icon;

  useEffect(() => {
    if (!open) return;
    const onOutside = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onOutside);
    return () => document.removeEventListener("pointerdown", onOutside);
  }, [open]);

  const pick = async (mode: HitlMode) => {
    if (mode === hitlMode) {
      setOpen(false);
      return;
    }
    const prev = hitlMode;
    setHitlMode(mode);
    setOpen(false);
    setSaving(true);
    try {
      await saveSettings({ hitl_mode: mode });
      const chosen = APPROVAL_TIERS.find((t) => t.mode === mode);
      toast(`审批权限已切换为：${chosen?.title || mode}`);
    } catch (err: unknown) {
      setHitlMode(prev);
      toast(err instanceof Error ? `切换权限失败：${err.message}` : "切换权限失败");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className={`approval-selector${compact ? " compact" : ""}`}
      ref={ref}
      onKeyDown={(e) => {
        if (open && e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          setOpen(false);
          triggerRef.current?.focus();
        }
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className={`approval-trigger mode-${current.mode}`}
        disabled={saving}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        title={`审批权限：${current.title} — ${current.desc}`}
        onClick={() => setOpen((v) => !v)}
      >
        <CurrentIcon size={13} className="approval-trigger-ic" aria-hidden="true" />
        <span>{current.shortLabel}</span>
        <ChevronDown size={12} className="approval-trigger-chev" aria-hidden="true" />
      </button>

      {open && (
        <div className="approval-popover" id={menuId} role="menu" aria-label="审批权限档位">
          <div className="approval-popover-head">
            <span>审批权限</span>
            <small>即时生效</small>
          </div>
          {APPROVAL_TIERS.map((tier) => {
            const Icon = tier.Icon;
            const active = tier.mode === hitlMode;
            return (
              <button
                key={tier.mode}
                type="button"
                role="menuitemradio"
                aria-checked={active}
                className={`approval-option mode-${tier.mode}${active ? " active" : ""}`}
                onClick={() => void pick(tier.mode)}
              >
                <span className="approval-opt-ic"><Icon size={15} /></span>
                <span className="approval-opt-body">
                  <span className="approval-opt-top">
                    <strong>{tier.title}</strong>
                    <em className="approval-opt-badge">{tier.badge}</em>
                  </span>
                  <span className="approval-opt-desc">{tier.desc}</span>
                </span>
                <span className="approval-opt-check">{active ? <Check size={14} /> : null}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
