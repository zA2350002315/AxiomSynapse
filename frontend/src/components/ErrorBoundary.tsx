import { Component, type ReactNode } from "react";

interface Props {
  children: ReactNode;
}
interface State {
  error: Error | null;
}

/* ================= React 错误边界 =================
   捕获子树渲染期 throw，避免整页白屏；显示优雅 fallback + 重试。
   注：window.onerror / unhandledrejection 由 ErrorBar 兜，但 React 渲染
   错误不会冒泡到 window，必须由错误边界接住——这是产品化防白屏的硬缺口。 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error) {
    // 留痕便于排查；不重复上抛到 ErrorBar（避免与 fallback 双显示）
    console.error("[ErrorBoundary]", error);
  }

  private reset = () => this.setState({ error: null });

  render() {
    const e = this.state.error;
    if (e) {
      return (
        <div className="err-boundary">
          <div className="err-boundary-card">
            <div className="err-boundary-icon">⚠️</div>
            <h3>页面出错了</h3>
            <p className="err-boundary-msg">{e.message || String(e)}</p>
            <button className="btn-new" onClick={this.reset}>
              重试
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
