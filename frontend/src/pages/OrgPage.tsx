import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { AliasEditor } from "../components/AliasEditor";
import { Avatar } from "../components/Avatar";
import { Backlinks } from "../components/Backlinks";
import { Icon } from "../components/Icon";
import { Markdown } from "../components/Markdown";
import { ObservationDialog } from "../components/ObservationDialog";
import { OrgDetails } from "../components/OrgDetails";
import { Faces, OrgPeople } from "../components/OrgPeople";
import { ResourceForm } from "../components/ResourceForm";
import { rememberPerson } from "../recent";
import { latestBatch } from "../review";
import { useJobs, usePeople } from "../state";
import { orgRef, subjectPath } from "../subjects";
import type { MediaFile, Org, SourceRecord } from "../types";
import { timeAgo } from "../util";
import { MediaGrid, RawEditor, SourceItem } from "./PersonPage";
import { ResourceCard } from "./ResourcesPage";

type Tab = "profile" | "people" | "knowledge" | "sources" | "media" | "markdown";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** What you know about the organization: your notes and documents (the resources that belong to it), and its links. */
function Knowledge({ org, onChanged }: { org: Org; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
  return (
    <section>
      <div className="library-tools">
        <span className="muted small">
          {org.resources.length
            ? "Notes and documents. They are on the Resources page too."
            : `Nothing is kept about ${org.name} yet: write a note, or add a document as a PDF, a .md file or a link.`}
        </span>
        <button type="button" className="btn primary" onClick={() => setAdding(true)} disabled={adding}>
          <Icon name="plus" size={16} /> Add note or document
        </button>
      </div>
      {adding && (
        <ResourceForm
          org={org.slug}
          onSaved={() => {
            setAdding(false);
            onChanged();
          }}
          onCancel={() => setAdding(false)}
        />
      )}
      <div className="resources">
        {org.resources.map((r) => (
          <ResourceCard key={r.slug} resource={r} />
        ))}
      </div>
      <Backlinks items={org.backlinks} />
    </section>
  );
}

/** One organization: its profile, who is part of it, what you keep about it, and the sources you consumed. */
export function OrgPage() {
  const { slug = "" } = useParams();
  const ref = orgRef(slug);
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) || "profile";
  const openSource = params.get("source");
  const observing = params.get("obs");
  const navigate = useNavigate();
  const { refresh } = usePeople();
  const { jobs, track } = useJobs();
  const [org, setOrg] = useState<Org | null>(null);
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [media, setMedia] = useState<MediaFile[]>([]);
  const [error, setError] = useState<string>();

  const finishedJobs = jobs.filter((j) => j.person === ref && j.status !== "running").length;
  const running = jobs.find((j) => j.person === ref && j.status === "running");

  const load = useCallback(async () => {
    try {
      const [o, s, m] = await Promise.all([api.org(slug), api.sources(ref), api.media(ref)]);
      rememberPerson(ref); // listed under Recent in the quick search
      setOrg(o);
      setSources(s);
      setMedia(m);
      setError(undefined);
    } catch (e) {
      setError(errMsg(e));
    }
  }, [slug, ref]);

  useEffect(() => {
    void load();
  }, [load, finishedJobs]);

  const saved = useCallback(
    (o: Org) => {
      setOrg(o);
      void refresh(); // the People page, search and the pages of its people show it too
    },
    [refresh],
  );
  const changed = useCallback(() => {
    void load();
    void refresh();
  }, [load, refresh]);

  const sourceMap = useMemo(() => new Map(sources.map((s) => [s.id, s])), [sources]);
  const reviewIds = useMemo(() => latestBatch(sources), [sources]);
  const setTab = (t: Tab) => setParams(t === "profile" ? {} : { tab: t });
  const cite = useCallback((id: string) => setParams({ tab: "sources", source: id }), [setParams]);

  async function rebuild() {
    if (!org) return;
    if (!confirm(`Re-merge all ${sources.length} sources into ${org.name}’s profile with Gemini?`)) return;
    try {
      track(await api.rebuild(ref));
    } catch (e) {
      alert(errMsg(e));
    }
  }

  async function remove() {
    if (!org) return;
    const stay = [
      org.members.some((m) => m.person) && "the profiles of its people",
      org.resources.length && "its notes and documents",
    ].filter(Boolean);
    const kept = stay.length ? ` You keep ${stay.join(" and ")}.` : "";
    if (!confirm(`Delete ${org.name}? The folder is moved to data/.trash (not erased).${kept}`)) return;
    try {
      await api.deleteOrg(slug);
      await refresh();
      navigate("/?tab=orgs");
    } catch (e) {
      alert(errMsg(e));
    }
  }

  if (error && !org) {
    return (
      <div className="page narrow empty-state">
        <h2>Couldn’t open this organization</h2>
        <p className="muted">{error}</p>
        <Link to="/?tab=orgs" className="btn">
          Back to organizations
        </Link>
      </div>
    );
  }
  if (!org) return <div className="page muted">Loading…</div>;
  const people = org.members.length;

  return (
    <div className="page">
      <header className="person-head">
        <Avatar person={org} size={92} />
        <div className="person-id min0">
          <h1>{org.name}</h1>
          <p className="rel">{org.relationship || "organization"}</p>
          <AliasEditor person={org} noun="other name" onSaved={saved} />
          {org.summary && <p className="summary">{org.summary}</p>}
          {org.tags.length > 0 && (
            <div className="tags">
              {org.tags.map((t) => (
                <span className="tag" key={t}>
                  {t}
                </span>
              ))}
            </div>
          )}
          {people > 0 && (
            <button type="button" className="org-people link-btn small" onClick={() => setTab("people")}>
              <Faces members={org.members} size={30} /> {people} {people === 1 ? "person" : "people"}
            </button>
          )}
        </div>
        <div className="head-actions col">
          <Link className="btn primary" to={`/consume?person=${encodeURIComponent(ref)}`}>
            <Icon name="consume" size={16} /> Add info
          </Link>
          <Link className="btn" to={`/advisor?focus=${encodeURIComponent(ref)}`}>
            <Icon name="chat" size={16} /> Ask advisor
          </Link>
          {reviewIds.length > 0 && (
            <Link
              className="btn"
              to={`${subjectPath(ref)}/review?sources=${reviewIds.join(",")}`}
              title={`Chat with the AI to correct what it took from the latest sources (${reviewIds.join(", ")})`}
            >
              <Icon name="sparkle" size={16} /> Review AI analysis
            </Link>
          )}
          <div className="row gap-s">
            <button
              type="button"
              className="icon-btn"
              title="Rebuild profile from all sources"
              onClick={rebuild}
              disabled={!sources.length || !!running}
            >
              <Icon name="refresh" size={16} />
            </button>
            <button type="button" className="icon-btn" title="Edit Markdown" onClick={() => setTab("markdown")}>
              <Icon name="edit" size={16} />
            </button>
            <button type="button" className="icon-btn danger" title="Delete organization" onClick={remove}>
              <Icon name="trash" size={16} />
            </button>
          </div>
        </div>
      </header>

      <OrgDetails org={org} onSaved={saved} />

      {running && (
        <div className="banner info">
          <span className="spinner" /> {running.stage ?? "Working…"} — this page refreshes automatically.
        </div>
      )}

      <div className="tabs" role="tablist">
        {(
          [
            ["profile", "Profile"],
            ["people", `People · ${people}`],
            ["knowledge", `Knowledge · ${org.resources.length}`],
            ["sources", `Sources · ${sources.length}`],
            ["media", `Media · ${media.length}`],
            ["markdown", "Markdown"],
          ] as [Tab, string][]
        ).map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "active" : ""} onClick={() => setTab(key)}>
            {label}
          </button>
        ))}
      </div>

      {tab === "profile" && (
        <article className="card profile">
          <Markdown text={org.body} slug={ref} sources={sourceMap} onCite={cite} links={org.links} />
          <footer className="profile-foot muted small">
            Updated {timeAgo(org.updated)} · {org.source_count} sources · stored as <code>orgs/{slug}/profile.md</code>
          </footer>
        </article>
      )}

      {tab === "people" && <OrgPeople org={org} onSaved={saved} />}

      {tab === "knowledge" && <Knowledge org={org} onChanged={changed} />}

      {tab === "sources" && (
        <div className="sources">
          {!sources.length && (
            <p className="muted center pad">
              No sources yet. <Link to={`/consume?person=${encodeURIComponent(ref)}`}>Consume some information</Link>.
            </p>
          )}
          {sources
            .slice()
            .reverse()
            .map((s) => (
              <SourceItem
                key={s.id}
                slug={ref}
                source={s}
                personName={org.name}
                onChanged={() => void load()}
                open={openSource === s.id}
                onToggle={() => setParams(openSource === s.id ? { tab: "sources" } : { tab: "sources", source: s.id })}
                onDeleted={() => {
                  setParams({ tab: "sources" });
                  changed();
                }}
              />
            ))}
        </div>
      )}

      {tab === "media" && (
        <MediaGrid
          slug={ref}
          media={media}
          sources={sources}
          avatar={org.avatar}
          profileBody={org.body}
          onObserve={(id) => setParams({ tab: "media", obs: id })}
          onDeleted={changed}
        />
      )}
      {tab === "media" && observing && sourceMap.get(observing) && (
        <ObservationDialog
          key={observing}
          slug={ref}
          source={sourceMap.get(observing)!}
          personName={org.name}
          onChanged={() => void load()}
          onClose={() => setParams({ tab: "media" }, { replace: true })}
        />
      )}

      {tab === "markdown" && (
        <RawEditor
          person={org}
          onSaved={(o) => {
            saved(o);
            setTab("profile");
          }}
        />
      )}
    </div>
  );
}
