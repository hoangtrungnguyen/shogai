import { useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { Avatar } from "../components/Avatar";
import { Highlight } from "../components/Highlight";
import { Icon } from "../components/Icon";
import { PeopleTabs } from "../components/PeopleTabs";
import { describeDue, KIND_LABEL, todayIso } from "../followUp";
import { buildIndex, searchPeople } from "../search";
import { usePeople } from "../state";
import type { PersonSummary } from "../types";
import { DEFAULT_PRIORITY, timeAgo } from "../util";
import { OrgList } from "./OrgList";

function NewPersonForm({ onClose }: { onClose: () => void }) {
  const { refresh } = usePeople();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [relationship, setRelationship] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    try {
      const person = await api.createPerson({ name: name.trim(), relationship: relationship.trim() });
      await refresh();
      navigate(`/consume?person=${encodeURIComponent(person.slug)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <form className="card new-person" onSubmit={submit}>
      <div className="field-row">
        <label className="field">
          <span>Name</span>
          <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Linh Trần" />
        </label>
        <label className="field">
          <span>Relationship to you</span>
          <input
            value={relationship}
            onChange={(e) => setRelationship(e.target.value)}
            placeholder="e.g. college friend, manager, sister"
          />
        </label>
      </div>
      {error && <p className="error-text">{error}</p>}
      <div className="actions">
        <button type="button" className="btn ghost" onClick={onClose}>
          Cancel
        </button>
        <button className="btn primary" disabled={!name.trim() || busy}>
          {busy ? "Creating…" : "Create & add info"}
        </button>
      </div>
    </form>
  );
}

/** The soonest open follow-up on a person's card: "Tomorrow · Lunch with Chi", in red when it's overdue. */
function NextFollowUp({ person, today }: { person: PersonSummary; today: string }) {
  const next = person.next_follow_up!;
  const due = describeDue(next, today);
  const more = person.open_follow_ups - 1;
  return (
    <p
      className={`person-card-next${due.overdue ? " overdue" : ""}`}
      title={`Next: ${KIND_LABEL[next.kind]} “${next.title}”, ${[due.date, due.time, due.relative].filter(Boolean).join(" · ")}`}
    >
      <Icon name={next.kind === "promise" ? "bell" : "calendar"} size={13} />
      <strong>{due.short}</strong>
      <span className="truncate">{next.title}</span>
      {more > 0 && <span className="more">+{more}</span>}
    </p>
  );
}

/** /: the people in your circle, or with ?tab=orgs the organizations. */
export function PeoplePage() {
  const [params] = useSearchParams();
  return params.get("tab") === "orgs" ? <OrgList /> : <PeopleList />;
}

function PeopleList() {
  const { people, loading, error } = usePeople();
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState("");
  const [followOnly, setFollowOnly] = useState(false);
  const [sort, setSort] = useState<"name" | "priority" | "updated" | "follow-up">("name");
  const today = todayIso();
  const overdue = (p: PersonSummary) => !!p.next_follow_up?.date && p.next_follow_up.date < today;
  const needle = query.trim();
  const followCount = people.filter((p) => p.properties.follow_up).length;
  const index = useMemo(() => buildIndex(people), [people]);
  // Name and nickname matches first (accents optional), then relationship, tags and summary.
  const hits = useMemo(
    () => (needle ? new Map(searchPeople(index, needle, { summary: true }).map((h) => [h.person.slug, h])) : null),
    [index, needle],
  );
  const shown = people
    .filter((p) => !followOnly || p.properties.follow_up)
    .filter((p) => !hits || hits.has(p.slug))
    .sort((a, b) => {
      if (hits) {
        const better = hits.get(b.slug)!.score - hits.get(a.slug)!.score;
        if (better) return better;
      }
      if (sort === "updated") return b.updated.localeCompare(a.updated);
      if (sort === "follow-up") {
        // Soonest follow-up first; then people marked for one without a date; then everyone else.
        const key = (p: PersonSummary) =>
          p.next_follow_up ? (p.next_follow_up.date ?? "9999") : p.properties.follow_up ? "99999" : "999999";
        const soon = key(a).localeCompare(key(b));
        if (soon) return soon;
      }
      if (sort === "priority" && a.properties.priority !== b.properties.priority)
        return a.properties.priority - b.properties.priority;
      return a.name.localeCompare(b.name);
    });

  /** The name with what the search matched marked. */
  function matchedName(p: PersonSummary) {
    const hit = hits?.get(p.slug);
    return hit && hit.field !== "alias" ? <Highlight text={p.name} ranges={hit.ranges} /> : p.name;
  }

  /** The nickname the search matched, if that's how it found them. */
  function matchedAlias(p: PersonSummary) {
    const hit = hits?.get(p.slug);
    if (hit?.field !== "alias" || !hit.alias) return null;
    return (
      <>
        aka <Highlight text={hit.alias} ranges={hit.ranges} /> ·{" "}
      </>
    );
  }

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>People</h1>
          <p className="sub">
            {people.length ? `${people.length} ${people.length === 1 ? "person" : "people"} in your circle` : "Your circle"}
          </p>
        </div>
        <div className="head-actions">
          {people.length > 0 && (
            <label className="search">
              <Icon name="search" size={16} />
              <input
                placeholder="Search name, nickname, tag…"
                aria-label="Search people"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => e.key === "Escape" && setQuery("")}
              />
            </label>
          )}
          <Link className="btn" to="/?tab=orgs&new=">
            <Icon name="org" size={16} /> Add organization
          </Link>
          <button className="btn primary" onClick={() => setAdding(true)}>
            <Icon name="plus" size={16} /> Add person
          </button>
        </div>
      </header>
      <PeopleTabs active="people" />

      {people.length > 0 && (
        <div className="people-tools">
          <button
            type="button"
            className={`follow ${followOnly ? "on" : ""}`}
            onClick={() => setFollowOnly((v) => !v)}
            title="Show only people marked follow_up"
          >
            <Icon name="flag" size={14} /> Follow up <span>{followCount}</span>
          </button>
          <label className="sort">
            Sort
            <select value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
              <option value="name">Name</option>
              <option value="priority">Priority (1 = highest)</option>
              <option value="updated">Recently updated</option>
              <option value="follow-up">Next follow-up</option>
            </select>
          </label>
        </div>
      )}

      {adding && <NewPersonForm onClose={() => setAdding(false)} />}
      {error && <div className="banner error">Could not load your circle: {error}</div>}

      {!loading && !people.length && !adding && (
        <div className="empty-state">
          <div className="enso" aria-hidden="true" />
          <h2>Begin your circle</h2>
          <p>
            Add someone who matters to you, then feed Shōgai photos, personal notes, videos or papers. Gemini turns them
            into a living, sourced profile your advisor can draw on.
          </p>
          <button className="btn primary" onClick={() => setAdding(true)}>
            <Icon name="plus" size={16} /> Add your first person
          </button>
        </div>
      )}

      <div className="people-grid">
        {shown.map((p) => (
          <Link key={p.slug} to={`/people/${encodeURIComponent(p.slug)}`} className="person-card card">
            <div className="person-card-top">
              <Avatar person={p} size={52} />
              <div className="min0 grow">
                <h3 className="truncate">{matchedName(p)}</h3>
                <p className="muted truncate">
                  {matchedAlias(p)}
                  {p.relationship || "relationship not set"}
                </p>
              </div>
              <div className="card-badges">
                <span
                  className={`prio${p.properties.priority >= DEFAULT_PRIORITY ? " low" : ""}`}
                  title="Priority (1 = highest)"
                >
                  P{p.properties.priority}
                </span>
                {p.properties.follow_up && (
                  <span className={`follow on${overdue(p) ? " overdue" : ""}`} title="Follow up">
                    <Icon name="flag" size={13} />
                  </span>
                )}
              </div>
            </div>
            <p className="person-summary">{p.summary || "No profile yet — add some information."}</p>
            {p.next_follow_up && <NextFollowUp person={p} today={today} />}
            {p.tags.length > 0 && (
              <div className="tags">
                {p.tags.slice(0, 5).map((t) => (
                  <span key={t} className="tag">
                    {t}
                  </span>
                ))}
              </div>
            )}
            <div className="person-card-foot">
              <span>
                {p.source_count} source{p.source_count === 1 ? "" : "s"}
              </span>
              <span>updated {timeAgo(p.updated)}</span>
            </div>
          </Link>
        ))}
      </div>
      {(needle || followOnly) && !shown.length && <p className="muted center">No one matches these filters.</p>}
    </div>
  );
}
