// The suggestion mode of a workspace: owners switch it for every board (editors override it per board in the editor).
// With it on, changes agents make over MCP wait as suggestions until someone accepts or rejects them.
import { Dialog, Loading, api } from "@manypens/shell";
import { useEffect, useId, useState } from "react";
import { errorMessage, t } from "./i18n";

export function SuggestionSettingsDialog(props: { workspaceId: string; onClose: () => void }) {
  const path = `/api/workspaces/${props.workspaceId}/suggestion-settings`;
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const id = useId();
  useEffect(() => {
    api<{ enabled: boolean }>("GET", path)
      .then((r) => setEnabled(r.enabled))
      .catch((err) => setError(errorMessage(err)));
  }, [path]);

  // The switch moves at once; it goes back if the server refuses the change.
  async function change(on: boolean) {
    setError("");
    setSaving(true);
    setEnabled(on);
    try {
      setEnabled((await api<{ enabled: boolean }>("PUT", path, { enabled: on })).enabled);
    } catch (err) {
      setEnabled(!on);
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      title={t("suggestions.settingsTitle")}
      onClose={props.onClose}
      className="share-dialog"
      testId="suggestion-settings"
      actions={
        <button type="button" className="secondary" onClick={props.onClose} data-testid="suggestion-settings-close">
          {t("share.close")}
        </button>
      }
    >
      <p className="muted">{t("suggestions.settingsIntro")}</p>
      {enabled === null && !error ? (
        <Loading />
      ) : (
        enabled !== null && (
          <label className={saving ? "switch-row disabled" : "switch-row"}>
            <span className="switch-text">
              <span className="switch-title" id={`${id}-title`}>
                {t("suggestions.settingsSwitch")}
              </span>
              <span className="switch-description" id={`${id}-description`}>
                {t("suggestions.settingsDescription")}
              </span>
            </span>
            <input
              type="checkbox"
              role="switch"
              className="switch"
              aria-labelledby={`${id}-title`}
              aria-describedby={`${id}-description`}
              checked={enabled}
              disabled={saving}
              onChange={(e) => void change(e.target.checked)}
              data-testid="suggestion-settings-switch"
            />
          </label>
        )
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
