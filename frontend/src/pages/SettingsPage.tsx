import * as Switch from "@radix-ui/react-switch";
import { useState } from "react";
import { api } from "../api";
import { FeedbackExplainer } from "../components/ConsentDialog";
import { Icon } from "../components/Icon";
import { useFeedback } from "../feedbackState";
import { askApp, IS_MAC } from "../platform";
import { usePeople } from "../state";
import { updateButton, updatesOff } from "../updates";
import { useUpdate } from "../updateState";

function when(iso: string | null): string {
  if (!iso) return "never";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Where the data is. The installed app can move it: it asks for the folder, copies the data and opens again. */
function DataFolderSettings() {
  const { health } = usePeople();
  return (
    <section className="card settings-section">
      <h2>Data folder</h2>
      <p className="muted">Everything you put into Shōgai is in this folder: people, notes, photos and recordings.</p>
      <dl className="settings-facts">
        <dt>Folder</dt>
        <dd>{health ? <code>{health.data_dir}</code> : <span className="muted">Loading…</span>}</dd>
      </dl>
      {health?.desktop ? (
        <>
          <div className="settings-actions">
            <button type="button" className="btn" onClick={() => askApp("change-folder")}>
              <Icon name="folder" size={16} /> Change folder…
            </button>
            <button type="button" className="btn ghost" onClick={() => askApp("show-data")}>
              {IS_MAC ? "Show in Finder" : "Show folder"}
            </button>
          </div>
          <p className="muted small">
            An empty folder gets a copy of your data; a Shōgai data folder is used as it is. Shōgai asks before it
            changes anything, and the old folder stays where it is.
          </p>
        </>
      ) : (
        health && (
          <p className="muted small">
            To keep it somewhere else, stop Shōgai, copy the folder there, set <code>SHOGAI_DATA_DIR</code> in{" "}
            <code>backend/.env</code> and start again. With Docker the setting is <code>SHOGAI_DATA_PATH</code>, and the
            folder above is the one inside the container.
          </p>
        )
      )}
    </section>
  );
}

/** The Mac app's updates: look for a new version once a day or now, and the way to the dialog that installs one. */
function UpdateSettings() {
  const { health } = usePeople();
  const { info, act, busy, error, dialog, show } = useUpdate();
  const [checked, setChecked] = useState(false);
  const button = updateButton(info);

  const check = async () => {
    setChecked(false);
    setChecked(await act(api.checkForUpdate));
  };
  return (
    <section className="card settings-section">
      <h2>Updates</h2>
      {!health?.updates ? (
        <p className="muted">{updatesOff(health?.offline)}</p>
      ) : !info ? (
        <p className="muted">Loading…</p>
      ) : (
        <>
          <label className="settings-switch">
            <Switch.Root
              className="switch"
              checked={info.auto}
              disabled={busy}
              onCheckedChange={(auto) => void act(() => api.setUpdateAuto(auto))}
            >
              <Switch.Thumb className="switch-thumb" />
            </Switch.Root>
            <span>Look for a new version once a day</span>
          </label>
          <p className="muted">
            Shōgai asks GitHub, where it is published, which version is the newest. It sends nothing about you or your
            notes, and downloads nothing until you say so.
          </p>
          <dl className="settings-facts">
            <dt>This version</dt>
            <dd>{info.version}</dd>
            <dt>Last checked</dt>
            <dd>{when(info.checked_at)}</dd>
          </dl>
          {info.offer?.problem && <p className="banner small">{info.offer.problem}</p>}
          <div className="settings-actions">
            {info.offer && button && (
              <button type="button" className="btn primary" onClick={() => show("update")}>
                <Icon name="refresh" size={16} /> {button.label}
              </button>
            )}
            <button type="button" className="btn" disabled={busy} onClick={() => void check()}>
              <Icon name="search" size={16} /> Check now
            </button>
            {info.notes && (
              <button type="button" className="btn ghost" onClick={() => show("news")}>
                What's new in {info.version}
              </button>
            )}
          </div>
          {checked && !info.offer && <p className="banner small">{info.version} is the newest version.</p>}
          {error && !dialog && <p className="banner error small">{error}</p>}
        </>
      )}
    </section>
  );
}

/** Settings: the data folder, the Mac app's updates, and feedback. Feedback's switch, what it sends, this install's id,
 *  the quick form on demand, and a way to delete what was sent (TSK-009.10). */
export function SettingsPage() {
  const { health } = usePeople();
  const { info, setConsent, openForm, refresh } = useFeedback();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string>();
  const [error, setError] = useState<string>();
  const on = info?.consent === true;

  const act = async (change: () => Promise<string | undefined>) => {
    setBusy(true);
    setError(undefined);
    setNote(undefined);
    try {
      setNote(await change());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const toggle = (allow: boolean) =>
    act(async () => {
      await setConsent(allow);
      return allow ? "Thank you: feedback is on." : "Feedback is off. What was counted and not sent yet is gone.";
    });
  const remove = () => {
    if (!window.confirm("Ask the feedback service to delete every rating and usage count this app has sent?")) return;
    void act(async () => {
      const { deleted } = await api.deleteFeedbackSent();
      await refresh();
      return deleted ? `Deleted ${deleted} item${deleted === 1 ? "" : "s"} from the feedback service.` : "Nothing to delete.";
    });
  };

  return (
    <div className="page narrow">
      <header className="page-head">
        <div>
          <h1>Settings</h1>
          <p className="sub">Choices about this app.</p>
        </div>
      </header>

      <DataFolderSettings />

      {health?.desktop && <UpdateSettings />}

      <section className="card settings-section">
        <h2>Feedback</h2>
        {!health?.feedback ? (
          <p className="muted">
            {health?.offline
              ? "Feedback is off while offline mode is on: nothing is counted or sent."
              : "Feedback is off in this copy of Shōgai (SHOGAI_FEEDBACK_URL=off): nothing is counted or sent."}
          </p>
        ) : !info ? (
          <p className="muted">Loading…</p>
        ) : (
          <>
            <label className="settings-switch">
              <Switch.Root
                className="switch"
                checked={on}
                disabled={busy}
                onCheckedChange={(checked) => void toggle(checked)}
              >
                <Switch.Thumb className="switch-thumb" />
              </Switch.Root>
              <span>Send feedback and usage counts to help improve Shōgai</span>
            </label>
            {info.consent === null && <p className="muted">You haven't chosen yet: nothing is counted or sent.</p>}
            <FeedbackExplainer />
            <dl className="settings-facts">
              <dt>Install id</dt>
              <dd>
                {info.install_id ? <code>{info.install_id}</code> : <span className="muted">none yet: made when you allow feedback</span>}
              </dd>
              {info.service && (
                <>
                  <dt>Sent to</dt>
                  <dd>
                    <code>{info.service}</code>
                  </dd>
                </>
              )}
              <dt>Last sent</dt>
              <dd>
                {when(info.last_sent)}
                {info.waiting > 0 && <span className="muted"> · {info.waiting} waiting to be sent</span>}
              </dd>
            </dl>
            <div className="settings-actions">
              <button type="button" className="btn" disabled={!on || busy} onClick={openForm}>
                <Icon name="star" size={16} /> Give feedback now
              </button>
              <button type="button" className="btn danger" disabled={busy || !info.install_id} onClick={remove}>
                <Icon name="trash" size={16} /> Delete what I've sent
              </button>
            </div>
          </>
        )}
        {note && <p className="banner small">{note}</p>}
        {error && <p className="banner error small">{error}</p>}
      </section>
    </div>
  );
}
