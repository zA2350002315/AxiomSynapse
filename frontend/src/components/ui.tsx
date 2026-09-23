/* ================= 设置面板设计原语（产品化基础组件） =================
   目标：消除各面板各自写 div 的"原始表单感"，统一卡片/芯片/开关/空态/加载骨架
   的视觉语义——后续所有面板逐步改用这里，改一处即全局一致。 */
import type { ReactNode, KeyboardEvent as ReactKeyboardEvent } from "react";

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

/** 空态：给引导而不是一片空白。icon 支持 ReactNode（SVG 图标）或 string（emoji/文字） */
export function Empty({
  icon,
  text,
  action,
}: {
  icon?: ReactNode;
  text: string;
  action?: ReactNode;
}) {
  return (
    <div className="ui-empty">
      {icon && <div className="ui-empty-icon">{icon}</div>}
      <div className="ui-empty-text">{text}</div>
      {action}
    </div>
  );
}

/** 加载骨架屏：text=文本行 / card=卡片(标题+内容) / avatar=头像+文本 / list=列表项(图标+标题+副标题) */
export function Skeleton({
  variant = "text",
  rows = 3,
}: {
  variant?: "text" | "card" | "avatar" | "list";
  rows?: number;
}) {
  if (variant === "card") {
    return (
      <div className="ui-skeleton ui-skeleton-card">
        <div className="ui-skeleton-title" />
        {Array.from({ length: rows }).map((_, i) => (
          <div className="ui-skeleton-row" key={i} style={{ height: 12, borderRadius: 6 }} />
        ))}
      </div>
    );
  }
  if (variant === "avatar") {
    return (
      <div className="ui-skeleton ui-skeleton-avatar">
        <div className="ui-skeleton-avatar-circle" />
        <div className="ui-skeleton-avatar-lines">
          <div className="ui-skeleton-row" style={{ height: 12, width: "60%", borderRadius: 6 }} />
          <div className="ui-skeleton-row" style={{ height: 10, width: "90%", borderRadius: 6 }} />
        </div>
      </div>
    );
  }
  if (variant === "list") {
    return (
      <div className="ui-skeleton">
        {Array.from({ length: rows }).map((_, i) => (
          <div className="ui-skeleton-list-item" key={i}>
            <div className="ui-skeleton-list-icon" />
            <div className="ui-skeleton-list-lines">
              <div className="ui-skeleton-row" style={{ height: 12, width: "50%", borderRadius: 6 }} />
              <div className="ui-skeleton-row" style={{ height: 10, width: "80%", borderRadius: 6 }} />
            </div>
          </div>
        ))}
      </div>
    );
  }
  // text（默认）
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
  options: { id: T; label: string; icon?: ReactNode }[];
  onChange: (v: T) => void;
}) {
  return (
    <div className="ui-segmented">
      {options.map((o) => (
        <button
          key={o.id}
          className={`ui-seg-item${value === o.id ? " active" : ""}`}
          aria-pressed={value === o.id}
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

/** 按钮：primary=品牌渐变 / ghost=轻 / danger=危险；sm/md/icon 三档；loading 内置禁用。
    icon prop 渲染在文字左侧；size="icon" 时为纯图标按钮（正方形）。 */
export function Button({
  children,
  onClick,
  variant = "ghost",
  size = "md",
  disabled,
  loading,
  title,
  type = "button",
  icon,
  className,
  ariaExpanded,
}: {
  children?: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "ghost" | "danger";
  size?: "sm" | "md" | "icon";
  disabled?: boolean;
  loading?: boolean;
  title?: string;
  type?: "button" | "submit";
  icon?: ReactNode;
  className?: string;
  ariaExpanded?: boolean;
}) {
  return (
    <button
      type={type}
      className={`ui-btn ui-btn-${variant} ui-btn-${size}${loading ? " ui-btn-loading" : ""}${className ? ` ${className}` : ""}`}
      onClick={onClick}
      disabled={disabled || loading}
      title={title}
      aria-label={title}
      aria-expanded={ariaExpanded}
    >
      {loading ? <span className="ui-spinner" aria-hidden="true" /> : icon}
      {children ? <span className="ui-btn-label">{children}</span> : null}
    </button>
  );
}

/** 标签页：收编 tp-tabs（右栏 pill）/ set-tabs（设置 line）——全仓唯一 tab 语义。
    pill=轻量分段切换；line=域级导航（底部指示线）。 */
export function Tabs<T extends string>({
  value,
  options,
  onChange,
  variant = "pill",
}: {
  value: T;
  options: { id: T; label: string; icon?: ReactNode }[];
  onChange: (v: T) => void;
  variant?: "pill" | "line";
}) {
  // 方向键/Home/End 在 tab 间循环移动焦点并切换（roving tabindex）
  const onTabKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const tabs = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
    if (!tabs.length) return;
    const idx = tabs.indexOf(document.activeElement as HTMLButtonElement);
    if (idx < 0) return;
    let next = -1;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    else return;
    e.preventDefault();
    tabs[next].focus();
    onChange(options[next].id);
  };
  return (
    <div className={`ui-tabs ui-tabs-${variant}`} role="tablist" onKeyDown={onTabKeyDown}>
      {options.map((o) => (
        <button
          key={o.id}
          role="tab"
          aria-selected={value === o.id}
          aria-controls={`tab-panel-${o.id}`}
          tabIndex={value === o.id ? 0 : -1}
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

/** 空状态引导：功能说明 + 快速开始按钮 + 示例用例（替代光秃秃的"还没有XX"） */
export function EmptyGuide({
  icon,
  title,
  description,
  actionLabel,
  onAction,
  examples,
}: {
  icon: string;
  title: string;
  description: string;
  actionLabel?: string;
  onAction?: () => void;
  examples?: string[];
}) {
  return (
    <div className="empty-guide">
      <div className="empty-guide-icon">{icon}</div>
      <div className="empty-guide-title">{title}</div>
      <div className="empty-guide-desc">{description}</div>
      {examples && examples.length > 0 && (
        <div className="empty-guide-examples">
          {examples.map((ex, i) => (
            <span key={i} className="empty-guide-example">· {ex}</span>
          ))}
        </div>
      )}
      {actionLabel && onAction && (
        <button className="empty-guide-action" onClick={onAction}>{actionLabel}</button>
      )}
    </div>
  );
}
/** 错误状态：加载失败时显示，带重试按钮（替代空白或"还没有XX"） */
export function ErrorState({
  message,
  onRetry,
}: {
  message?: string;
  onRetry: () => void;
}) {
  return (
    <div className="error-state">
      <div className="error-state-icon">⚠️</div>
      <div className="error-state-title">加载失败</div>
      <div className="error-state-desc">{message || "网络请求失败，请检查后端服务是否正常运行。"}</div>
      <button className="error-state-retry" onClick={onRetry}>↻ 重试</button>
    </div>
  );
}

/** 用量进度条：显示当前值/最大值，颜色随使用率变化 */
export function UsageBar({
  value,
  max,
  label,
}: {
  value: number;
  max: number;
  label?: string;
}) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  const color = pct > 90 ? "var(--danger)" : pct > 70 ? "var(--warning)" : "var(--success)";
  return (
    <div>
      {label && (
        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, opacity: 0.6, marginBottom: 4 }}>
          <span>{label}</span>
          <span>{value} / {max}</span>
        </div>
      )}
      <div style={{ height: 4, borderRadius: 2, backgroundColor: "var(--bg-secondary)", overflow: "hidden" }}>
        <div style={{ height: "100%", width: `${pct}%`, backgroundColor: color, transition: "width 0.3s" }} />
      </div>
    </div>
  );
}