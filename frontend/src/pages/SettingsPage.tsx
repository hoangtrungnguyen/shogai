import * as Switch from "@radix-ui/react-switch";
import { useState } from "react";
import { api } from "../api";
import { FeedbackExplainer } from "../components/ConsentDialog";
import { Icon } from "../components/Icon";
import { useFeedback } from "../feedbackState";
import { usePeople } from "../state";

function when(iso: string | null): string {
  if (!iso) return "never";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Settings: for now, feedback. Its switch, what it sends, this install's id, the quick form on demand, and a way to
 *  delete what was sent (TSK-009.10). */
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
          <p className="sub">Choices about this app, saved in your data folder.</p>
        </div>
      </header>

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
