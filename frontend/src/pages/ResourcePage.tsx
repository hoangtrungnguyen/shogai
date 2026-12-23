import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, resourceFileUrl } from "../api";
import { Icon } from "../components/Icon";
import { Markdown } from "../components/Markdown";
import { ResourceForm } from "../components/ResourceForm";
import type { ResourceDetail, ResourceFileDetail } from "../types";
import { formatBytes, timeAgo } from "../util";
import { targetPath } from "../wikiLinks";
import { siteOf } from "./ResourcesPage";

const FRONTMATTER = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/;

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The resource itself: a PDF to open in a tab of its own, or a Markdown file shown here. */
function FileCard({ slug, file }: { slug: string; file: ResourceFileDetail }) {
  const about = [
    file.kind === "pdf" ? "PDF" : "Markdown",
    file.pages && `${file.pages} page${file.pages === 1 ? "" : "s"}`,
    formatBytes(file.size),
  ];
  return (
    <section className="card resource-file">
      <header>
        <span className="kind-badge k-academic">
          <Icon name="file" size={18} />
        </span>
        <div className="grow min0">
          <h2>{file.name}</h2>
          <p className="muted small">{about.filter(Boolean).join(" · ")}</p>
        </div>
        <a className="btn" href={resourceFileUrl(slug)} target="_blank" rel="noreferrer noopener">
          <Icon name="open" size={15} /> Open
        </a>
      </header>
      {!file.readable && (
        <p className="muted small">
          No text could be read from this file (a scan, or it has a password), so the advisor can only use your note.
        </p>
      )}
      {file.markdown?.trim() && (
        <div className="resource-file-text">
          <Markdown text={file.markdown.replace(FRONTMATTER, "")} links={file.links} />
          {file.cut && <p className="muted small">Only the start is shown here. Open the file to read all of it.</p>}
        </div>
      )}
    </section>
  );
}

/** One resource: your note with its [[links]], its file, and the resources and people that link to it. */
export function ResourcePage() {
  const { slug = "" } = useParams();
  const navigate = useNavigate();
  const [resource, setResource] = useState<ResourceDetail>();
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    let live = true;
    setResource(undefined);
    setEditing(false);
    setError(undefined);
    api.resource(slug).then(
      (r) => live && setResource(r),
      (e) => live && setError(errMsg(e)),
    );
    return () => {
      live = false;
    };
  }, [slug]);

  async function remove() {
    if (!resource) return;
    const n = resource.backlinks.length;
    const links = n ? ` ${n} other page${n === 1 ? " links" : "s link"} to it; the link will lead nowhere.` : "";
    const parts = resource.file ? "its note and its file" : "its note";
    if (!confirm(`Delete “${resource.name}”, with ${parts}? They move to data/.trash.${links}`)) return;
    try {
      await api.deleteResource(resource.slug);
      navigate("/resources", { replace: true });
    } catch (e) {
      setError(errMsg(e));
    }
  }

  return (
    <div className="page resource-page">
      <Link to="/resources" className="back-link muted small">
        <Icon name="back" size={14} /> Resources
      </Link>
      {error && <div className="banner error">{error}</div>}
      {!resource && !error && <p className="muted">Loading…</p>}
      {resource && (
        <>
          <header className="page-head">
            <div className="min0">
              <h1>{resource.name}</h1>
              {resource.url && (
                <p className="sub">
                  <a href={resource.url} target="_blank" rel="noreferrer noopener" title={resource.url}>
                    {siteOf(resource.url)} <Icon name="open" size={13} />
                  </a>
                </p>
              )}
            </div>
            {!editing && (
              <div className="head-actions">
                <button type="button" className="btn" onClick={() => setEditing(true)}>
                  <Icon name="edit" size={15} /> Edit
                </button>
                <button type="button" className="icon-btn danger" title="Delete this resource" onClick={remove}>
                  <Icon name="trash" size={16} />
                </button>
              </div>
            )}
          </header>

          {editing ? (
            <ResourceForm
              resource={resource}
              onSaved={(saved) => {
                setResource(saved);
                setEditing(false);
              }}
              onCancel={() => setEditing(false)}
            />
          ) : (
            <article className="card resource-note">
              {resource.markdown ? (
                <Markdown text={resource.markdown} links={resource.links} />
              ) : (
                <p className="muted">
                  No note yet.{" "}
                  <button type="button" className="link-btn" onClick={() => setEditing(true)}>
                    Write one
                  </button>
                </p>
              )}
              <footer className="profile-foot muted small">
                Edited {timeAgo(resource.updated)} · stored as <code>resources/{resource.slug}.md</code>
              </footer>
            </article>
          )}

          {!editing && resource.file && <FileCard slug={resource.slug} file={resource.file} />}

          {!editing && resource.backlinks.length > 0 && (
            <section className="backlinks">
              <h2>Linked from</h2>
              <ul>
                {resource.backlinks.map((b) => (
                  <li key={`${b.kind}/${b.slug}`}>
                    <Link to={targetPath(b)}>
                      <Icon name={b.kind === "person" ? "user" : "book"} size={14} /> {b.name}
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}
