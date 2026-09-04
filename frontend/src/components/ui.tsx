/* ================= 设置面板设计原语（产品化基础组件） =================
   目标：消除各面板各自写 div 的"原始表单感"，统一卡片/芯片/开关/空态/加载骨架
   的视觉语义——后续所有面板逐步改用这里，改一处即全局一致。 */
import type { ReactNode } from "react";

/** 分组卡片：带标题 + 可选描述 + 右侧操作区 */
export function Card({
  title,
  desc,
  actions,
  children,
}: {
  title?: string;
  desc?: string;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="ui-card">
      {(title || actions) && (
        <header className="ui-card-head">
          <div>
            {title && <h4 className="ui-card-title">{title}</h4>}
            {desc && <p className="ui-card-desc">{desc}</p>}
          </div>
          {actions && <div className="ui-card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

/** 状态芯片：ok=已挂载/成功；warn=异常；muted=中性标签 */
export function Chip({
  tone = "muted",
  children,
  title,
}: {
  tone?: "ok" | "warn" | "danger" | "muted";
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`ui-chip ui-chip-${tone}`} title={title}>
      {children}
    </span>
  );
}

/** 开关：统一交互与状态色（受控） */
export function Switch({
  checked,
  onChange,
  labelOn = "已启用",
  labelOff = "已禁用",
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  labelOn?: string;
  labelOff?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      className={`ui-switch${checked ? " on" : ""}${disabled ? " disabled" : ""}`}
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
    >
      <span className="ui-switch-knob" />
      <span className="ui-switch-label">{checked ? labelOn : labelOff}</span>
    </button>
  );
}

/** 空态：给引导而不是一片空白 */
export function Empty({
  icon = "🗂",
  text,
  action,
}: {
  icon?: string;
  text: string;
  action?: ReactNode;
}) {
  return (
    <div className="ui-empty">
      <div className="ui-empty-icon">{icon}</div>
      <div className="ui-empty-text">{text}</div>
      {action}
    </div>
  );
}

/** 加载骨架 */
export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="ui-skeleton">
      {Array.from({ length: rows }).map((_, i) => (
        <div className="ui-skeleton-row" key={i} />
      ))}
    </div>
  );
}

/** 面板内分段控件（二级 tab，替代堆一级 tab） */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T;
  options: { id: T; label: string; icon?: string }[];
  onChange: (v: T) => void;
}) {
  return (
    <div className="ui-segmented">
      {options.map((o) => (
        <button
          key={o.id}
          className={`ui-seg-item${value === o.id ? " active" : ""}`}
          onClick={() => onChange(o.id)}
        >
          {o.icon && <span>{o.icon} </span>}
          {o.label}
        </button>
      ))}
    </div>
  );
}
