import { Component, useState, type ReactNode } from "react";
import { Button } from "./ui";
import { AlertTriangle, RefreshCw, ChevronDown } from "../lib/icons";

interface Props {
  children: ReactNode;
  /** 错误边界名称，用于日志区分 */
  name?: string;
}
interface State {
  error: Error | null;
}

/* ================= React 错误边界 =================
   捕获子树渲染期 throw，避免整页白屏；显示优雅 fallback + 重试 + 错误详情展开。
   注：window.onerror / unhandledrejection 由 ErrorBar 兜，但 React 渲染
   错误不会冒泡到 window，必须由错误边界接住——这是产品化防白屏的硬缺口。 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error) {
    // 留痕便于排查；不重复上抛到 ErrorBar（避免与 fallback 双显示）
    console.error(`[ErrorBoundary${this.props.name ? `:${this.props.name}` : ""}]`, error);
  }

  private reset = () => this.setState({ error: null });
  private reload = () => window.location.reload();

  render() {
    const e = this.state.error;
    if (e) {
      return <ErrorFallback error={e} onReset={this.reset} onReload={this.reload} />;
    }
    return this.props.children;
  }
}

/* 错误 fallback UI：独立函数组件，可用 hooks（详情展开状态） */
function ErrorFallback({
  error,
  onReset,
  onReload,
}: {
  error: Error;
  onReset: () => void;
  onReload: () => void;
}) {
  const [showDetail, setShowDetail] = useState(false);
  return (
    <div className="err-boundary">
      <div className="err-boundary-card">
        <div className="err-boundary-icon">
          <AlertTriangle size={32} />
        </div>
        <h3>页面出错了</h3>
        <p className="err-boundary-msg">{error.message || String(error)}</p>
        <div className="err-boundary-actions">
          <Button variant="primary" icon={<RefreshCw />} onClick={onReset}>重试</Button>
          <Button variant="ghost" onClick={onReload}>刷新页面</Button>
        </div>
        {error.stack && (
          <div className="err-boundary-detail">
            <button
              className="err-boundary-detail-toggle"
              onClick={() => setShowDetail((v) => !v)}
            >
              {showDetail ? <ChevronDown size={12} style={{ transform: "rotate(180deg)" }} /> : <ChevronDown size={12} />}
              {showDetail ? "收起详情" : "查看错误详情"}
            </button>
            {showDetail && (
              <pre className="err-boundary-stack">{error.stack}</pre>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
