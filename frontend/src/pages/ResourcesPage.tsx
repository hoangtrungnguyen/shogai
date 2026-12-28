import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { ResourceForm } from "../components/ResourceForm";
import { ResourceTabs } from "../components/ResourceTabs";
import { foldWords } from "../search";
import { usePeople } from "../state";
import type { OrgSummary, ResourceSummary } from "../types";
import { timeAgo } from "../util";
import { targetPath } from "../wikiLinks";
import { LibraryPage } from "./LibraryPage";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** "example.org" for a link, to show where it goes. */
export function siteOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** `org`: the organization it belongs to, where that isn't plain. */
export function ResourceCard({ resource, org }: { resource: ResourceSummary; org?: OrgSummary }) {
  const path = targetPath({ kind: "resource", slug: resource.slug });
  return (
    <article className="card resource">
      <span className="kind-badge k-audio">
        <Icon name="book" size={18} />
      </span>
      <div className="grow min0">
        <h3 className="my-resource-name">
          <Link to={path}>{resource.name}</Link>
        </h3>
        {resource.excerpt && <p className="my-resource-excerpt">{resource.excerpt}</p>}
        <p className="muted small my-resource-meta">
          {org && (
            <Link to={targetPath({ kind: "org", slug: org.slug })}>
              <Icon name="org" size={12} /> {org.name}
            </Link>
          )}
          {resource.url && (
            <a href={resource.url} target="_blank" rel="noreferrer noopener">
              <Icon name="open" size={12} /> {siteOf(resource.url)}
            </a>
          )}
          {resource.file && (
            <span className="my-resource-file" title={resource.file.name}>
              <Icon name="file" size={12} /> {resource.file.kind === "pdf" ? "PDF" : ".md file"}
            </span>
          )}
          <span>edited {timeAgo(resource.updated)}</span>
        </p>
      </div>
    </article>
  );
}

function MyResources() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const [resources, setResources] = useState<ResourceSummary[]>();
  const [error, setError] = useState<string>();
  const [query, setQuery] = useState("");
  const { orgs } = usePeople();
  const orgOf = (r: ResourceSummary) => orgs.find((org) => org.slug === r.org);
  const newName = params.get("new"); // "" from the button, a name from a [[link]] to something not added yet
  const adding = newName !== null;

  useEffect(() => {
    api.resources().then(setResources, (e) => setError(errMsg(e)));
  }, []);

  const words = foldWords(query);
  const shown = (resources ?? []).filter((r) => {
    const text = foldWords(`${r.name} ${orgOf(r)?.name ?? ""} ${r.url ?? ""} ${r.file?.name ?? ""} ${r.excerpt}`);
    return words.every((w) => text.some((t) => t.startsWith(w)));
  });
  const add = () => setParams({ new: "" });

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Resources</h1>
          <p className="sub">Books, articles, tools, places: anything worth keeping, each with your own note.</p>
        </div>
        <div className="head-actions">
          <button type="button" className="btn primary" onClick={add} disabled={adding}>
            <Icon name="plus" size={16} /> Add resource
          </button>
        </div>
      </header>
      <ResourceTabs active="mine" />
      {error && <div className="banner error">{error}</div>}

      {adding && (
        <ResourceForm
          key={newName}
          name={newName}
          onSaved={(saved) => navigate(targetPath({ kind: "resource", slug: saved.slug }), { replace: true })}
          onCancel={() => setParams({}, { replace: true })}
        />
      )}

      {!resources && !error && <p className="muted">Loading…</p>}
      {resources?.length === 0 && !adding && (
        <div className="empty-state">
          <div className="enso" aria-hidden="true" />
          <h2>No resources yet</h2>
          <p>
            Add a book, an article or a tool, with its PDF or .md file if you have it, and write what you think of it. In
            your note, <code>[[Name]]</code> links
            to someone’s profile or to another resource.
          </p>
          <button type="button" className="btn primary" onClick={add}>
            <Icon name="plus" size={16} /> Add your first resource
          </button>
        </div>
      )}
      {!!resources?.length && (
        <>
          <div className="library-tools">
            <span className="muted small">
              {resources.length} resource{resources.length === 1 ? "" : "s"} · stored in <code>data/resources</code>
            </span>
            <label className="search">
              <Icon name="search" size={16} />
              <input placeholder="Filter resources…" value={query} onChange={(e) => setQuery(e.target.value)} />
            </label>
          </div>
          <div className="resources">
            {shown.map((r) => (
              <ResourceCard key={r.slug} resource={r} org={orgOf(r)} />
            ))}
          </div>
          {!shown.length && <p className="muted center pad">Nothing matches this filter.</p>}
        </>
      )}
    </div>
  );
}

/** /resources: your own resources, or with ?tab=mentioned the academic works found in people's notes. */
export function ResourcesPage() {
  const [params] = useSearchParams();
  return params.get("tab") === "mentioned" ? <LibraryPage /> : <MyResources />;
}
