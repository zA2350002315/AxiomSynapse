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

/** 状态徽标（T7/T8）：ok=通过 / warn=待办 / danger=失败 / active=进行中——程序状态灯、验收结果 */
export function Badge({
  tone = "muted",
  children,
  title,
}: {
  tone?: "ok" | "warn" | "danger" | "active" | "muted";
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`ui-badge ui-badge-${tone}`} title={title}>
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

/** 内联加载态（spinner + 可选文案），统一按钮 / 区块的加载反馈，替代各组件散写 spinner */
export function Loading({ text, inline }: { text?: string; inline?: boolean }) {
  return (
    <span className={inline ? "ui-loading ui-loading-inline" : "ui-loading"}>
      <span className="ui-spinner" aria-hidden="true" />
      {text && <span className="ui-loading-text">{text}</span>}
    </span>
  );
}

/** 按钮（T1）：primary=品牌渐变 / ghost=轻 / danger=危险；sm/md 两档；loading 内置禁用。
    消费令牌（--grad/--line/--red），不写魔法色。 */
export function Button({
  children,
  onClick,
  variant = "ghost",
  size = "md",
  disabled,
  loading,
  title,
  type = "button",
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "ghost" | "danger";
  size?: "sm" | "md";
  disabled?: boolean;
  loading?: boolean;
  title?: string;
  type?: "button" | "submit";
}) {
  return (
    <button
      type={type}
      className={`ui-btn ui-btn-${variant} ui-btn-${size}${loading ? " ui-btn-loading" : ""}`}
      onClick={onClick}
      disabled={disabled || loading}
      title={title}
    >
      {loading ? <span className="ui-spinner" aria-hidden="true" /> : null}
      {children}
    </button>
  );
}

/** 标签页（T1）：收编 tp-tabs（右栏 pill）/ set-tabs（设置 line）——全仓唯一 tab 语义。
    pill=轻量分段切换；line=域级导航（底部指示线）。 */
export function Tabs<T extends string>({
  value,
  options,
  onChange,
  variant = "pill",
}: {
  value: T;
  options: { id: T; label: string; icon?: string }[];
  onChange: (v: T) => void;
  variant?: "pill" | "line";
}) {
  return (
    <div className={`ui-tabs ui-tabs-${variant}`} role="tablist">
      {options.map((o) => (
        <button
          key={o.id}
          role="tab"
          aria-selected={value === o.id}
          className={`ui-tab${value === o.id ? " on" : ""}`}
          onClick={() => onChange(o.id)}
        >
          {o.icon && <span aria-hidden>{o.icon}</span>}
          {o.label}
        </button>
      ))}
    </div>
  );
}
