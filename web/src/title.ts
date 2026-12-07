// Title of the browser tab: the name of the board, the workspace, or the page before the name of the application.
// With several boards open, the tab shows which is which. Pages without a name of their own (home, login) are
// named like the application.
import { useEffect } from "react";
import { APP_NAME } from "./version";

/** Sets the title while the page is shown; afterward the tab is named like the application again. */
export function useTitle(name: string | null | undefined): void {
  useEffect(() => {
    document.title = name ? `${name} · ${APP_NAME}` : APP_NAME;
    return () => {
      document.title = APP_NAME;
    };
  }, [name]);
}
