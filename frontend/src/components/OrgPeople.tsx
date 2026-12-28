import { useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { usePeople } from "../state";
import { subjectPath } from "../subjects";
import type { Org, OrgMember, OrgMemberInput, OrgSuggestion, PersonSummary } from "../types";
import { Avatar } from "./Avatar";
import { Icon } from "./Icon";
import { PersonPicker } from "./PersonPicker";

const MAX_FACES = 6;

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** What an avatar shows of someone in an organization: who they are in your circle, or only their name. */
function useFaces() {
  const { people } = usePeople();
  return useMemo(() => {
    const bySlug = new Map(people.map((p) => [p.slug, p]));
    return (m: Pick<OrgMember, "person" | "name">): Pick<PersonSummary, "slug" | "name" | "avatar"> =>
      (m.person && bySlug.get(m.person)) || { slug: m.person ?? "", name: m.name, avatar: null };
  }, [people]);
}

/** The first few people of an organization, as a row of faces. */
export function Faces({ members, size = 26 }: { members: OrgMember[]; size?: number }) {
  const face = useFaces();
  const more = members.length - MAX_FACES;
  return (
    <span className="faces">
      {members.slice(0, MAX_FACES).map((m) => (
        <span key={m.id} title={m.role ? `${m.name}, ${m.role}` : m.name}>
          <Avatar person={face(m)} size={size} />
        </span>
      ))}
      {more > 0 && <span className="muted small">+{more}</span>}
    </span>
  );
}

/** What someone does there, written in place: Enter or leaving the field saves it, Escape doesn't. */
function RoleInput({ member, onDone }: { member: OrgMember; onDone: (role: string | null) => void }) {
  const [text, setText] = useState(member.role);
  const done = useRef(false); // Enter also makes the field lose the focus
  function finish(role: string | null) {
    if (done.current) return;
    done.current = true;
    onDone(role);
  }
  return (
    <input
      className="member-role"
      autoFocus
      maxLength={200}
      aria-label={`What ${member.name} does there`}
      placeholder="What they do there, e.g. designer, until 2024"
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => finish(text)}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) return; // an input method (e.g. Telex) is composing
        if (e.key === "Enter") finish(text);
        else if (e.key === "Escape") finish(null);
      }}
    />
  );
}

/** Who is part of an organization (orgs/<slug>/members.md): add, change or remove them, and who else may be in it. */
export function OrgPeople({ org, onSaved }: { org: Org; onSaved: (org: Org) => void }) {
  const face = useFaces();
  const [editing, setEditing] = useState<string | null>(null); // whose role is being written
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function run(change: Promise<Org>): Promise<Org | undefined> {
    setBusy(true);
    setError(undefined);
    try {
      const saved = await change;
      onSaved(saved);
      return saved;
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  /** Add someone, then ask what they do there when that isn't known. */
  async function add({ person, name, role }: OrgMemberInput) {
    const before = new Set(org.members.map((m) => m.id));
    const saved = await run(api.addMember(org.slug, { person, name, role }));
    const added = saved?.members.find((m) => !before.has(m.id));
    if (added && !added.role) setEditing(added.id);
  }

  function setRole(m: OrgMember, role: string | null) {
    setEditing(null);
    if (role === null || role.trim() === m.role) return;
    void run(api.setMember(org.slug, m.id, { person: m.person, name: m.name, role }));
  }

  function remove(m: OrgMember) {
    const stays = m.person ? " Their profile stays." : "";
    if (confirm(`Take ${m.name} off the people of ${org.name}?${stays}`)) void run(api.removeMember(org.slug, m.id));
  }

  return (
    <section>
      <div className="member-add">
        <PersonPicker
          value=""
          onChange={(person) => void add({ person })}
          onName={(name) => void add({ name })}
          exclude={org.members.flatMap((m) => m.person ?? [])}
          label={`Add someone to ${org.name}`}
          placeholder="Add someone: type their name…"
        />
      </div>
      {error && <p className="error-text">{error}</p>}
      {!org.members.length && (
        <p className="muted small">
          Nobody is listed at {org.name} yet. Pick someone from your circle, or type the name of someone who isn’t in it.
        </p>
      )}

      <ul className="members">
        {org.members.map((m) => (
          <li key={m.id} className="card member">
            <Avatar person={face(m)} size={40} />
            <div className="grow min0">
              {m.person ? (
                <Link className="member-name truncate" to={subjectPath(m.person)}>
                  {m.name}
                </Link>
              ) : (
                <span className="member-name truncate" title="Not in your circle">
                  {m.name}
                </span>
              )}
              {editing === m.id ? (
                <RoleInput member={m} onDone={(role) => setRole(m, role)} />
              ) : (
                <button
                  type="button"
                  className="link-btn member-role"
                  title="Change what they do there"
                  onClick={() => setEditing(m.id)}
                  disabled={busy}
                >
                  {m.role || "Add what they do there"}
                </button>
              )}
            </div>
            <button
              type="button"
              className="icon-btn tiny danger"
              title="Take off the list"
              aria-label={`Take ${m.name} off the list`}
              onClick={() => remove(m)}
              disabled={busy}
            >
              <Icon name="x" size={14} />
            </button>
          </li>
        ))}
      </ul>

      {org.suggestions.length > 0 && <Suggestions people={org.suggestions} onAdd={add} disabled={busy} />}
    </section>
  );
}

function Suggestions({
  people,
  onAdd,
  disabled,
}: {
  people: OrgSuggestion[];
  onAdd: (who: OrgMemberInput) => void;
  disabled: boolean;
}) {
  const face = useFaces();
  return (
    <div className="suggested">
      <h2>Also part of it?</h2>
      <p className="muted small">Named in its sources or notes, or their own profile names it. Click someone to add them.</p>
      <ul className="tags">
        {people.map((s) => (
          <li key={s.person ?? s.name}>
            <button type="button" className="contact" title={s.why} onClick={() => onAdd(s)} disabled={disabled}>
              <Avatar person={face(s)} size={20} />
              <span className="truncate">{s.role ? `${s.name}, ${s.role}` : s.name}</span>
              <Icon name="plus" size={13} />
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
