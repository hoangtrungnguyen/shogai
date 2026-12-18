import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { askConsent } from "../feedback";
import { useFeedback } from "../feedbackState";
import { usePeople } from "../state";

/** What feedback sends and what it never does: the consent dialog and the Settings page say the same. */
export function FeedbackExplainer({ id }: { id?: string }) {
  return (
    <div className="feedback-what" id={id}>
      <p>If you allow it, Shōgai sends the developer:</p>
      <ul>
        <li>your answers to an occasional quick form: a rating, a few ready-made comments and, if you like, a few words;</li>
        <li>
          once a week, counts: which kinds of page you opened (such as “a person's page”, never which person), how many
          AI jobs ran and failed, and how many calls went to each model.
        </li>
      </ul>
      <p>
        <strong>Never</strong> your notes, the people in them or their names, photos, files, questions or answers.
      </p>
      <p className="muted">They go, with a random install id, to the developer's feedback service on Google Cloud.</p>
    </div>
  );
}

/** Asked once, on first use, unless the Mac app's model setup is on screen (`blocked`). Allow and Don't allow weigh
 *  the same; closing it without choosing asks again next time the app opens. */
export function ConsentDialog({ blocked }: { blocked: boolean }) {
  const { health } = usePeople();
  const { info, setConsent } = useFeedback();
  const [later, setLater] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const open = askConsent(health, info, blocked) && !later;

  const choose = async (allow: boolean) => {
    setBusy(true);
    setError(undefined);
    try {
      await setConsent(allow);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog.Root open={open} onOpenChange={(next) => !next && setLater(true)}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="consent card" aria-describedby="consent-what">
          <Dialog.Title className="consent-title">Help improve Shōgai?</Dialog.Title>
          <Dialog.Description asChild>
            <div>
              <FeedbackExplainer id="consent-what" />
            </div>
          </Dialog.Description>
          {error && <p className="banner error small">{error}</p>}
          <div className="consent-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => void choose(true)}>
              Allow
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => void choose(false)}>
              Don't allow
            </button>
          </div>
          <p className="consent-note">You can change this, and delete what you've sent, in Settings.</p>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
