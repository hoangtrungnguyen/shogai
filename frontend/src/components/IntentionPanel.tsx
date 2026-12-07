import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Person } from "../types";
import { timeAgo } from "../util";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

const PROMPTS = [
  "What do you want this relationship to become?",
  "What would you like to do for them, or with them?",
  "What do you hope to learn from them, or ask of them?",
  "What do you want to avoid or repair?",
];

/**
 * The user's intention for this relationship (people/<slug>/intention.md), in their own words. No AI model
 * rewrites it; the advisor reads it and shapes its advice towards it.
 */
export function IntentionPanel({ person, onSaved }: { person: Person; onSaved: (p: Person) => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(person.intention);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const ref = useRef<HTMLTextAreaElement>(null);
  const first = person.name.split(/\s+/).slice(-1)[0];
  const dirty = text.trim() !== person.intention.trim();

  useEffect(() => {
    if (!editing) setText(person.intention);
  }, [person.intention, editing]);

  useEffect(() => {
    if (editing) ref.current?.focus();
  }, [editing]);

  // Leaving the page with unsaved words asks first.
  useEffect(() => {
    if (!editing || !dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [editing, dirty]);

  async function save() {
    setBusy(true);
    setError(undefined);
    try {
      onSaved(await api.setIntention(person.slug, text));
      setEditing(false);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  function cancel() {
    if (dirty && !confirm("Drop the changes to your intention?")) return;
    setText(person.intention);
    setEditing(false);
    setError(undefined);
  }

  if (editing)
    return (
      <div className="card intention editing">
        <label className="intention-label" htmlFor="intention-text">
          My intention with {first}
        </label>
        <textarea
          id="intention-text"
          ref={ref}
          value={text}
          rows={10}
          placeholder={PROMPTS.join("\n")}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && dirty && !busy) void save();
            if (e.key === "Escape") cancel();
          }}
        />
        <p className="muted small">
          Markdown works. Only you and the advisor read this: it is kept in{" "}
          <code>people/{person.slug}/intention.md</code>, no AI model rewrites it, and it never goes on your public
          page.
        </p>
        {error && <p className="error-text">{error}</p>}
        <div className="actions">
          <button type="button" className="btn ghost" onClick={cancel} disabled={busy}>
            Cancel
          </button>
          <button type="button" className="btn primary" onClick={save} disabled={busy || !dirty}>
            <Icon name="check" size={15} /> {busy ? "Saving…" : "Save intention"}
          </button>
        </div>
      </div>
    );

  if (!person.intention)
    return (
      <div className="card intention empty">
        <div className="enso small" aria-hidden="true" />
        <h2>What is your intention with {first}?</h2>
        <p className="muted">
          Write down what you want for this relationship. The advisor keeps it in mind and tells you when something
          helps or works against it.
        </p>
        <ul className="intention-prompts muted small">
          {PROMPTS.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
        <button type="button" className="btn primary" onClick={() => setEditing(true)}>
          <Icon name="edit" size={15} /> Write my intention
        </button>
      </div>
    );

  return (
    <article className="card intention">
      <header className="intention-head">
        <span className="intention-label">My intention with {first}</span>
        <button type="button" className="btn ghost small" onClick={() => setEditing(true)}>
          <Icon name="edit" size={14} /> Edit
        </button>
      </header>
      <Markdown text={person.intention} slug={person.slug} />
      <footer className="profile-foot muted small">
        {person.intention_updated ? `Updated ${timeAgo(person.intention_updated)} · ` : ""}stored as{" "}
        <code>people/{person.slug}/intention.md</code> · the advisor reads it
      </footer>
    </article>
  );
}
