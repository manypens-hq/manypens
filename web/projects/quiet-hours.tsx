// The quiet hours of a workspace: a window of the day in a time zone in which runs with nothing new poll Projects
// only once an hour. The menu of the project list opens them in a dialog: owners change the start, the end and the
// time zone; editors and viewers read what holds and whether it is the default of the server.
import { useEffect, useId, useState } from "react";
import { Dialog, Loading, Menu, api } from "@manypens/shell";
import "./quiet-hours.css";
import { FormDialog } from "./dialogs";
import { text } from "./texts";
import type { Role } from "./types";
import { failureText, type App } from "./ui";

/** The quiet hours as the server gives them; `default` when the workspace has not set its own, and
 * `unknownTimezone` when it set a time zone the server does not know (the default holds then). */
export type QuietHours = {
  timezone: string;
  start: string;
  end: string;
  default: boolean;
  unknownTimezone: string | null;
};

/** The names of the time zones the browser knows, for the choice in the form (UTC among them). */
function timeZones(): string[] {
  const known = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return known.includes("UTC") ? known : ["UTC", ...known];
}

/** The menu of the head of the project list, with the quiet hours of the workspace. */
export function WorkspaceMenu(props: { app: App; workspaceId: string; role: Role }) {
  const { app } = props;
  const [open, setOpen] = useState(false);
  return (
    <>
      <Menu
        items={[{ id: "quiet-hours", label: text(app.language, "quiet.menu") }]}
        onSelect={() => setOpen(true)}
        label={text(app.language, "workspaces.more")}
        align="end"
        testId="workspace-menu"
      />
      {open && (
        <QuietHoursDialog
          app={app}
          workspaceId={props.workspaceId}
          canChange={props.role === "owner"}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

/** What holds now, in one line, and where it comes from. */
function Current(props: { app: App; hours: QuietHours }) {
  const { app, hours } = props;
  const lang = app.language;
  return (
    <div className="projects-quiet-current" data-testid="quiet-current">
      <p className="projects-quiet-window" data-testid="quiet-window">
        {hours.start === hours.end
          ? text(lang, "quiet.none")
          : text(lang, "quiet.window", { start: hours.start, end: hours.end, timezone: hours.timezone })}
      </p>
      <p className="muted" data-testid="quiet-origin" data-default={hours.default}>
        {text(lang, hours.default ? "quiet.default" : "quiet.own")}
      </p>
      {hours.unknownTimezone && (
        <p className="error" role="alert" data-testid="quiet-unknown-zone">
          {text(lang, "quiet.unknownZone", { timezone: hours.unknownTimezone })}
        </p>
      )}
    </div>
  );
}

export function QuietHoursDialog(props: { app: App; workspaceId: string; canChange: boolean; onClose: () => void }) {
  const { app, workspaceId, onClose } = props;
  const lang = app.language;
  const path = `/api/projects/workspaces/${workspaceId}/quiet-hours`;
  const [hours, setHours] = useState<QuietHours | null>(null);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    let current = true;
    api<QuietHours>("GET", path).then(
      (found) => current && setHours(found),
      (err: unknown) => current && setFailure(failureText(lang, err)),
    );
    return () => {
      current = false;
    };
  }, [path, lang]);

  if (!hours || !props.canChange)
    return (
      <Dialog
        title={text(lang, "quiet.title")}
        onClose={onClose}
        testId="quiet-hours"
        actions={
          <button type="button" className="secondary" data-autofocus onClick={onClose}>
            {text(lang, "quiet.close")}
          </button>
        }
      >
        <p className="modal-text">{text(lang, "quiet.intro")}</p>
        {hours ? (
          <>
            <Current app={app} hours={hours} />
            <p className="muted">{text(lang, "quiet.readOnly")}</p>
          </>
        ) : failure ? (
          <p className="error" role="alert">
            {failure}
          </p>
        ) : (
          <Loading shape="rows" />
        )}
      </Dialog>
    );
  return <QuietHoursForm app={app} path={path} hours={hours} onClose={onClose} />;
}

/** The form of an owner: start and end as times of the day, and the time zone, chosen from the known ones or typed. */
function QuietHoursForm(props: { app: App; path: string; hours: QuietHours; onClose: () => void }) {
  const { app, hours, onClose } = props;
  const lang = app.language;
  const [start, setStart] = useState(hours.start);
  const [end, setEnd] = useState(hours.end);
  const [timezone, setTimezone] = useState(hours.timezone);
  const ids = useId();
  const [zones] = useState(timeZones);
  return (
    <FormDialog
      app={app}
      title={text(lang, "quiet.title")}
      submit={text(lang, "quiet.save")}
      intro={text(lang, "quiet.intro")}
      ready={start !== "" && end !== "" && timezone.trim() !== ""}
      onSubmit={async () => {
        await api("PUT", props.path, { timezone: timezone.trim(), start, end });
        onClose();
      }}
      onClose={onClose}
      testId="quiet-hours"
    >
      <Current app={app} hours={hours} />
      <div className="projects-quiet-times">
        <div className="field">
          <label htmlFor={`${ids}-start`}>{text(lang, "quiet.start")}</label>
          <input
            id={`${ids}-start`}
            type="time"
            value={start}
            onChange={(e) => setStart(e.target.value)}
            required
            data-testid="quiet-start"
          />
        </div>
        <div className="field">
          <label htmlFor={`${ids}-end`}>{text(lang, "quiet.end")}</label>
          <input id={`${ids}-end`} type="time" value={end} onChange={(e) => setEnd(e.target.value)} required data-testid="quiet-end" />
        </div>
      </div>
      <div className="field">
        <label htmlFor={`${ids}-zone`}>{text(lang, "quiet.timezone")}</label>
        <input
          id={`${ids}-zone`}
          value={timezone}
          onChange={(e) => setTimezone(e.target.value)}
          list={`${ids}-zones`}
          autoComplete="off"
          spellCheck={false}
          required
          data-testid="quiet-timezone"
        />
        <datalist id={`${ids}-zones`}>
          {zones.map((z) => (
            <option key={z} value={z} />
          ))}
        </datalist>
      </div>
      <p className="muted projects-quiet-hint">{text(lang, "quiet.hint")}</p>
    </FormDialog>
  );
}
