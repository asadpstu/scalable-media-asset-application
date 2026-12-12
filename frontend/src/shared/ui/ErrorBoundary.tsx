import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";
import { Button } from "./Button";
import { EmptyState } from "./Feedback";

interface Props {
  children: ReactNode;
  /** Changing this value clears the error (e.g. the current page). */
  resetKey?: unknown;
  fullPage?: boolean;
}

interface State {
  error: Error | null;
}

/** Contains a rendering failure to one area instead of blanking the app. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("UI error", error, info.componentStack);
  }

  componentDidUpdate(previous: Props) {
    if (this.state.error && previous.resetKey !== this.props.resetKey) this.setState({ error: null });
  }

  render() {
    if (!this.state.error) return this.props.children;
    const body = (
      <EmptyState
        icon={AlertTriangle}
        title="This view could not be displayed"
        action={
          <Button variant="primary" icon={RotateCcw} onClick={() => (this.props.fullPage ? window.location.reload() : this.setState({ error: null }))}>
            {this.props.fullPage ? "Reload the console" : "Try again"}
          </Button>
        }
      >
        Something unexpected went wrong. Your uploads and data are safe.
      </EmptyState>
    );
    return this.props.fullPage ? <div style={{ minHeight: "100vh", display: "grid", placeItems: "center" }}>{body}</div> : <div className="card">{body}</div>;
  }
}
