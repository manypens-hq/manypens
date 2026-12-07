// A page instead of an empty window when a part of the interface fails while it renders: without an error boundary,
// React removes the whole tree of its root after such an error. The shell puts its interface below one (main.tsx); a
// tool renders into a React root of its own and puts its pages below one as well (sdk.ts; Draw: draw/index.tsx).
import { Component, type ReactNode } from "react";
import { t } from "./i18n";

export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  // React reports the error itself (console.error).
  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <section className="card state-card" data-testid="crash">
        <h1>{t("app.crash.title")}</h1>
        <p role="alert">{t("app.crash.text")}</p>
        <button type="button" onClick={() => window.location.reload()} data-testid="crash-reload">
          {t("app.crash.reload")}
        </button>
      </section>
    );
  }
}
