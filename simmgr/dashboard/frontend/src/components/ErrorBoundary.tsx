import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  error?: Error;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = {};

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Dashboard render error", error, info);
  }

  render() {
    if (this.state.error) {
      return (
        <section className="page">
          <article className="card error-card">
            <h2>Dashboard panel crashed</h2>
            <p>This section hit a frontend render error, but the server is still running.</p>
            <pre>{this.state.error.message}</pre>
            <button onClick={() => this.setState({ error: undefined })}>Try rendering again</button>
          </article>
        </section>
      );
    }
    return this.props.children;
  }
}
