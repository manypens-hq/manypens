import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ErrorBoundary } from "./errorboundary";
import { provideModules } from "./modules";
import "./styles.css";
import "./pages.css";
import { initTheme } from "./theme";
import { initTooltips } from "./tooltip";

// Before any tool loads: the libraries and the parts of the shell that the tools use (modules.ts)
provideModules();
initTheme();
initTooltips();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
