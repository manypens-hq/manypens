// What a page of Draw shows when its data could not be loaded for another reason than a missing right: no
// connection, a limit on requests, or an error of the server. Such a failure may pass, so the message comes with a
// button that loads the data again; a missing right (refused) has a message of its own instead.
import { useEffect, useRef, useState } from "react";
import { t } from "./i18n";

/** The attempts of a page to load its data: `attempt` counts those started with the button (0 for the first load),
 * for the effect that loads, and `retry` starts one more. The count starts again at 0 for another `page` (the id of
 * the board, for example), in the same render, so that its first load is not taken for an attempt of the button. */
export function useLoadAttempts(page = ""): { attempt: number; retry: () => void } {
  const [state, setState] = useState({ page, attempt: 0 });
  if (state.page !== page) setState({ page, attempt: 0 });
  const attempt = state.page === page ? state.attempt : 0;
  return { attempt, retry: () => setState((s) => ({ page: s.page, attempt: s.attempt + 1 })) };
}

/** The message of a failed load as an error (testId `load-error`) and a button that asks the page to load its data
 * again (`onRetry`): only the request is repeated, the page is not reloaded. With `toHome`, a second button leads to
 * the start page; a guest of a read link has none. As a card of its own, or with `inline` as a part of the card it
 * stands in; as a card, the message is the heading of the page.
 * While the data loads again, the page shows its loading state in place of the message, and the button is gone with
 * the focus. With `retried` (the failed attempt was started with the button), the button takes the focus when the
 * message appears again, so that the keyboard stays where it was; on the first load of a page it takes none. */
export function LoadError(props: {
  text: string;
  onRetry: () => void;
  retried?: boolean;
  toHome?: () => void;
  inline?: boolean;
  testId?: string;
}) {
  const retryButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (props.retried) retryButton.current?.focus();
  }, [props.retried]);
  // As a card of its own the message is the only content of the page, and so its heading; a heading keeps its role,
  // so the text in it is announced
  const content = (
    <>
      {props.inline ? (
        <p className="error state-text" role="alert" data-testid="load-error">
          {props.text}
        </p>
      ) : (
        <h1 className="error state-text" data-testid="load-error">
          <span role="alert">{props.text}</span>
        </h1>
      )}
      <div className="load-error-actions">
        <button type="button" ref={retryButton} onClick={props.onRetry} data-testid="load-retry">
          {t("state.retry")}
        </button>
        {props.toHome && (
          <button type="button" className="secondary" onClick={props.toHome}>
            {t("state.toHome")}
          </button>
        )}
      </div>
    </>
  );
  return props.inline ? (
    <div className="load-error" data-testid={props.testId}>
      {content}
    </div>
  ) : (
    <section className="card state-card" data-testid={props.testId}>
      {content}
    </section>
  );
}
