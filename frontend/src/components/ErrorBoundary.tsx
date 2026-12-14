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

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error) {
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
