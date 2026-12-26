import * as RadioGroup from "@radix-ui/react-radio-group";
import * as ToggleGroup from "@radix-ui/react-toggle-group";
import { useEffect, useState } from "react";
import { api } from "../api";
import { MAX_TEXT } from "../feedback";
import { useFeedback } from "../feedbackState";
import { Icon } from "./Icon";

type Outcome = "sent" | "saved";
const STARS = [1, 2, 3, 4, 5];

/** The quick form: a card in the bottom-right corner with 1-5 stars, ready-made comments and optional words. It comes
 *  by itself at most twice a week, or from Settings ▸ Give feedback now. Send and ✕ both count as shown. */
export function QuickFeedback() {
  const { info, formOpen, closeForm, refresh } = useFeedback();
  const [rating, setRating] = useState(0);
  const [chips, setChips] = useState<string[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!formOpen) return;
    setRating(0);
    setChips([]);
    setText("");
    setOutcome(undefined);
    setError(undefined);
  }, [formOpen]);

  useEffect(() => {
    if (!outcome) return;
    const timer = window.setTimeout(closeForm, outcome === "sent" ? 2500 : 5000);
    return () => window.clearTimeout(timer);
  }, [outcome, closeForm]);

  if (!formOpen || info?.consent !== true) return null;

  const shown = () => void api.feedbackShown().catch(() => undefined);
  const dismiss = () => {
    if (!outcome) shown();
    closeForm();
  };
  const send = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const { sent } = await api.sendFeedback(rating, chips, text.trim());
      setOutcome(sent ? "sent" : "saved");
      shown();
      void refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="quick-feedback card" role="dialog" aria-labelledby="qf-title">
      <header className="qf-head">
        <h2 id="qf-title">How is Shōgai working for you?</h2>
        <button type="button" className="icon-btn tiny" aria-label="Close" title="Close" onClick={dismiss}>
          <Icon name="x" size={14} />
        </button>
      </header>
      {outcome === "sent" && (
        <p className="qf-done">
          <Icon name="check" size={16} /> Thank you, it's sent.
        </p>
      )}
      {outcome === "saved" && (
        <p className="qf-done">
          <Icon name="check" size={16} /> Saved, will send when you're online.
        </p>
      )}
      {!outcome && (
        <>
          <RadioGroup.Root
            className="qf-stars"
            aria-label="Your rating, 1 to 5 stars"
            orientation="horizontal"
            value={rating ? String(rating) : ""}
            onValueChange={(value) => setRating(Number(value))}
          >
            {STARS.map((n) => (
              <RadioGroup.Item
                key={n}
                value={String(n)}
                className={`qf-star${n <= rating ? " lit" : ""}`}
                aria-label={`${n} of 5`}
                title={`${n} of 5`}
              >
                <Icon name="star" size={24} />
              </RadioGroup.Item>
            ))}
          </RadioGroup.Root>
          <ToggleGroup.Root
            type="multiple"
            className="qf-chips"
            aria-label="What stood out"
            value={chips}
            onValueChange={setChips}
          >
            {info.chips.map((chip) => (
              <ToggleGroup.Item key={chip.id} value={chip.id} className="qf-chip">
                {chip.label}
              </ToggleGroup.Item>
            ))}
          </ToggleGroup.Root>
          <textarea
            className="qf-text"
            rows={3}
            maxLength={MAX_TEXT}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Anything else? (optional; please leave out names and personal details)"
            aria-label="Anything else (optional)"
          />
          {error && <p className="qf-error">{error}</p>}
          <div className="qf-actions">
            <span className="muted">Sent without your notes or people.</span>
            <button type="button" className="btn primary small" disabled={!rating || busy} onClick={() => void send()}>
              <Icon name="send" size={14} /> Send
            </button>
          </div>
        </>
      )}
    </section>
  );
}
