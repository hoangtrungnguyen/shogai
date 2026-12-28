import { useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { Avatar } from "../components/Avatar";
import { Icon } from "../components/Icon";
import { Faces } from "../components/OrgPeople";
import { PeopleTabs } from "../components/PeopleTabs";
import { buildIndex, searchPeople } from "../search";
import { usePeople } from "../state";
import { asPerson, subjectPath } from "../subjects";
import type { OrgSummary } from "../types";
import { timeAgo } from "../util";

function NewOrgForm({ onClose }: { onClose: () => void }) {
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
    setError(undefined);
    try {
      const org = await api.createOrg({ name: name.trim(), relationship: relationship.trim() });
      await refresh();
      navigate(subjectPath(org.ref), { replace: true });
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
          <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Harbor Labs" />
        </label>
        <label className="field">
          <span>What it is to you</span>
          <input
            value={relationship}
            onChange={(e) => setRelationship(e.target.value)}
            placeholder="e.g. my employer, a client, my university"
          />
        </label>
      </div>
      {error && <p className="error-text">{error}</p>}
      <div className="actions">
        <button type="button" className="btn ghost" onClick={onClose}>
          Cancel
        </button>
        <button className="btn primary" disabled={!name.trim() || busy}>
          {busy ? "Creating…" : "Create organization"}
        </button>
      </div>
    </form>
  );
}

function OrgCard({ org }: { org: OrgSummary }) {
  const n = org.members.length;
  return (
    <Link to={subjectPath(org.ref)} className="person-card card">
      <div className="person-card-top">
        <Avatar person={org} size={52} />
        <div className="min0 grow">
          <h3 className="truncate">{org.name}</h3>
          <p className="muted truncate">{org.relationship || "organization"}</p>
        </div>
      </div>
      <p className="person-summary">{org.summary || "No profile yet — add some information."}</p>
      {n > 0 && (
        <p className="org-people muted small">
          <Faces members={org.members} /> {n} {n === 1 ? "person" : "people"}
        </p>
      )}
      {org.tags.length > 0 && (
        <div className="tags">
          {org.tags.slice(0, 5).map((t) => (
            <span key={t} className="tag">
              {t}
            </span>
          ))}
        </div>
      )}
      <div className="person-card-foot">
        <span>
          {org.source_count} source{org.source_count === 1 ? "" : "s"}
        </span>
        <span>updated {timeAgo(org.updated)}</span>
      </div>
    </Link>
  );
}

/** The Organizations tab of the People page: companies, schools, clubs… `?new` opens the form that adds one. */
export function OrgList() {
  const { orgs, loading, error } = usePeople();
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const adding = params.has("new");
  const needle = query.trim();
  const index = useMemo(() => buildIndex(orgs.map(asPerson)), [orgs]);
  const shown = useMemo(() => {
    if (!needle) return orgs;
    const byRef = new Map(orgs.map((org) => [org.ref, org]));
    return searchPeople(index, needle, { summary: true }).map((hit) => byRef.get(hit.person.slug)!);
  }, [orgs, index, needle]);
  const add = () => setParams({ tab: "orgs", new: "" });

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>People</h1>
          <p className="sub">The organizations around you, and who is part of them</p>
        </div>
        <div className="head-actions">
          {orgs.length > 0 && (
            <label className="search">
              <Icon name="search" size={16} />
              <input
                placeholder="Search name, tag…"
                aria-label="Search organizations"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => e.key === "Escape" && setQuery("")}
              />
            </label>
          )}
          <button type="button" className="btn primary" onClick={add} disabled={adding}>
            <Icon name="plus" size={16} /> Add organization
          </button>
        </div>
      </header>
      <PeopleTabs active="orgs" />

      {adding && <NewOrgForm onClose={() => setParams({ tab: "orgs" }, { replace: true })} />}
      {error && <div className="banner error">Could not load your circle: {error}</div>}

      {!loading && !error && !orgs.length && !adding && (
        <div className="empty-state">
          <div className="enso" aria-hidden="true" />
          <h2>No organizations yet</h2>
          <p>
            Add a company, a school or a club: list who is part of it, keep your notes and documents about it, and feed
            Shōgai photos, thoughts, papers or links to build its profile.
          </p>
          <button type="button" className="btn primary" onClick={add}>
            <Icon name="plus" size={16} /> Add your first organization
          </button>
        </div>
      )}
      <div className="people-grid">
        {shown.map((org) => (
          <OrgCard key={org.slug} org={org} />
        ))}
      </div>
      {needle && !shown.length && <p className="muted center">No organization matches this search.</p>}
    </div>
  );
}
