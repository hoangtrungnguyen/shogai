import { useRef, useState, type KeyboardEvent } from "react";
import { api } from "../api";
import type { Person } from "../types";
import { Icon } from "./Icon";

const MAX_LENGTH = 80; // the server's limit for one nickname

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));
const tidy = (s: string) => s.normalize("NFC").replace(/\s+/g, " ").trim();
const same = (a: string, b: string) => tidy(a).toLowerCase() === tidy(b).toLowerCase();

/** A person's nicknames (`aliases`) as removable chips, and an input that adds one on Enter or comma. */
export function AliasEditor({ person, onSaved }: { person: Person; onSaved: (p: Person) => void }) {
  const aliases = person.aliases;
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [note, setNote] = useState<string>();
  const input = useRef<HTMLInputElement>(null);

  async function save(next: string[]): Promise<Person | undefined> {
    setBusy(true);
    setError(undefined);
    setNote(undefined);
    try {
      const saved = await api.setAliases(person.slug, next);
      onSaved(saved);
      return saved;
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  /** Add each comma-separated nickname in `value` that isn't there yet. */
  async function add(value: string) {
    const added: string[] = [];
    for (const part of value.split(",")) {
      const alias = tidy(part);
      if (alias && ![...aliases, ...added].some((a) => same(a, alias))) added.push(alias);
    }
    if (!added.length) {
      setText("");
      return;
    }
    const saved = await save([...aliases, ...added]);
    if (!saved) return; // keep the text so it can be fixed
    setText("");
    const dropped = added.filter((a) => !saved.aliases.some((s) => same(s, a)));
    if (dropped.length) setNote(`${dropped.join(", ")}: that’s already ${saved.name}’s name.`);
  }

  async function remove(alias: string, fromKeyboard: boolean) {
    if (await save(aliases.filter((a) => a !== alias)) && fromKeyboard) input.current?.focus();
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return; // an input method (e.g. Telex) is composing
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      if (!busy) void add(text);
    } else if (e.key === "Escape") {
      setText("");
      setError(undefined);
      e.currentTarget.blur();
    }
  }

  return (
    <div className="aliases" role="group" aria-label="Nicknames">
      {aliases.length > 0 && <span className="aliases-label">aka</span>}
      {aliases.map((a) => (
        <span className="alias" key={a}>
          {a}
          <button
            type="button"
            title={`Remove “${a}”`}
            aria-label={`Remove nickname ${a}`}
            disabled={busy}
            onClick={(e) => void remove(a, e.detail === 0)}
          >
            <Icon name="x" size={12} />
          </button>
        </span>
      ))}
      <label className="alias-add" title="Enter or comma adds it">
        <Icon name="plus" size={12} />
        <input
          ref={input}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          readOnly={busy}
          maxLength={MAX_LENGTH}
          placeholder="Add nickname"
          aria-label="Add nickname"
          enterKeyHint="done"
          autoComplete="off"
        />
      </label>
      {error && <p className="alias-msg error-text">{error}</p>}
      {note && <p className="alias-msg muted">{note}</p>}
    </div>
  );
}
