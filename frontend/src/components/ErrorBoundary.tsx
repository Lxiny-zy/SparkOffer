import { Component, ReactNode } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { errorRequestId } from "../api/client";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
  copied: boolean;
}

export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null, copied: false };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error, copied: false };
  }

  private copyDiagnostics = async () => {
    const { error } = this.state;
    if (!error) return;
    // Bundle everything needed to look the failure up server-side: the request id
    // resolves to the backend stack on /diagnostics, the rest covers pure-frontend
    // crashes that never reached the backend at all.
    const report = [
      `诊断号: ${errorRequestId(error) || "（无 — 该错误未到达后端）"}`,
      `消息: ${error.message}`,
      `页面: ${window.location.pathname}`,
      `时间: ${new Date().toISOString()}`,
      error.stack ? `堆栈:\n${error.stack}` : "",
    ].filter(Boolean).join("\n");
    try {
      await navigator.clipboard.writeText(report);
      this.setState({ copied: true });
    } catch {
      // Clipboard is unavailable over plain HTTP on some browsers; the id is
      // rendered on screen anyway, so this is a convenience, not the only path.
      this.setState({ copied: false });
    }
  };

  render() {
    if (!this.state.error) return this.props.children;

    const requestId = errorRequestId(this.state.error);

    return (
      // sig-root is required here: this boundary sits OUTSIDE AppShell/Landing
      // (which normally provide it), so without it the fallback renders in the
      // legacy purple base theme instead of the sig blueprint language.
      <div className="sig-root bg-bg text-text flex flex-col items-center justify-center p-10 md:p-15 gap-4 min-h-screen">
        <div className="text-2xl font-bold text-text">出了点问题</div>
        <div className="text-sm text-dim max-w-[400px] text-center break-words">
          {this.state.error?.message || "未知错误"}
        </div>

        {requestId && (
          <div className="sig-card px-3 py-2 flex items-center gap-2 text-xs">
            <span className="text-dim">诊断号</span>
            <code className="font-mono font-bold">{requestId}</code>
          </div>
        )}

        <div className="flex items-center gap-2 mt-2 flex-wrap justify-center">
          <Button
            variant="default"
            onClick={() => this.setState({ error: null, copied: false })}
          >
            重试
          </Button>
          <Button variant="outline" onClick={this.copyDiagnostics}>
            {this.state.copied ? "已复制" : "复制诊断信息"}
          </Button>
        </div>

        <div className="flex items-center gap-4 text-sm">
          <Link
            to="/"
            className="text-primary hover:underline"
            onClick={() => this.setState({ error: null, copied: false })}
          >
            返回首页
          </Link>
          {requestId && (
            <Link
              to={`/diagnostics?request_id=${encodeURIComponent(requestId)}`}
              className="text-primary hover:underline"
              onClick={() => this.setState({ error: null, copied: false })}
            >
              查看后端堆栈
            </Link>
          )}
        </div>
      </div>
    );
  }
}
