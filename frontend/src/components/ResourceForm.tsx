import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type KeyboardEvent } from "react";
import { api } from "../api";
import { usePeople } from "../state";
import type { ResourceDetail } from "../types";
import { importedName } from "../wikiLinks";
import { Icon } from "./Icon";
import { LinkTextarea } from "./LinkTextarea";

const MAX_NOTE_BYTES = 1_000_000; // the API takes notes of up to a million characters
const MAX_FILE_MB = { pdf: 100, md: 5 }; // as in backend/shogai/resources.py

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

interface Props {
  /** The resource to edit; leave it out to add one. */
  resource?: ResourceDetail;
  /** The name a new resource starts with. */
  name?: string;
  /** The organization (its slug) a new resource belongs to: this is a note or a document about it. */
  org?: string;
  onSaved: (saved: ResourceDetail) => void;
  onCancel: () => void;
}

/** Add or edit a resource: its name, its link, its PDF or .md file, whose it is, and your Markdown note about it. */
export function ResourceForm({ resource, name: startName = "", org: startOrg = "", onSaved, onCancel }: Props) {
  const { orgs } = usePeople();
  const start = {
    name: resource?.name ?? startName,
    url: resource?.url ?? "",
    note: resource?.markdown ?? "",
    org: resource?.org ?? startOrg,
  };
  const [name, setName] = useState(start.name);
  const [org, setOrg] = useState(start.org);
  const [url, setUrl] = useState(start.url);
  const [note, setNote] = useState(start.note);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [picked, setPicked] = useState<File>(); // the new PDF or .md file
  const [dropped, setDropped] = useState(false); // the file it has goes
  const noteFile = useRef<HTMLInputElement>(null);
  const ownFile = useRef<HTMLInputElement>(null);
  const stored = useRef<ResourceDetail>(undefined); // saved, though its file wasn't: trying again adds no second one
  const edited = name !== start.name || org !== start.org || url !== start.url || note !== start.note;
  const dirty = edited || !!picked || dropped;
  const own = resource?.slug;
  const kept = dropped ? null : resource?.file;

  // Leaving the page with unsaved words asks first.
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  async function importNote(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // the same file can be picked again
    if (!file) return;
    if (file.size > MAX_NOTE_BYTES) return setError(`${file.name} is larger than 1 MB.`);
    if (note.trim() && !confirm(`Replace the note with the text of ${file.name}?`)) return;
    const text = await file.text();
    setNote(text);
    if (!name.trim()) setName(importedName(file.name, text));
    setError(undefined);
  }

  async function pickFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const kind = /\.pdf$/i.test(file.name) ? "pdf" : /\.(?:md|markdown)$/i.test(file.name) ? "md" : null;
    if (!kind) return setError("The file must be a PDF or a Markdown (.md) file.");
    if (file.size > MAX_FILE_MB[kind] * 1024 * 1024) {
      return setError(`${file.name} is larger than ${MAX_FILE_MB[kind]} MB.`);
    }
    if (kind === "pdf" && !(await file.slice(0, 1024).text()).includes("%PDF-")) {
      return setError(`${file.name} is not a PDF.`);
    }
    setPicked(file);
    setError(undefined);
    if (!name.trim()) setName(importedName(file.name, kind === "md" ? await file.text() : ""));
  }

  function removeFile() {
    if (picked) setPicked(undefined);
    else setDropped(true);
  }

  async function save() {
    if (!name.trim() || busy) return;
    setBusy(true);
    setError(undefined);
    const body = { name, url, markdown: note, ...(org !== (resource?.org ?? "") ? { org } : {}) };
    let noteSaved = false;
    try {
      const slug = own ?? stored.current?.slug;
      let saved = await (slug ? api.saveResource(slug, body) : api.createResource(body));
      stored.current = saved;
      noteSaved = true;
      if (picked) saved = await api.putResourceFile(saved.slug, picked);
      else if (dropped && saved.file) saved = await api.deleteResourceFile(saved.slug);
      onSaved(saved);
    } catch (e) {
      setError(noteSaved ? `Saved, except for the file: ${errMsg(e)}` : errMsg(e));
      setBusy(false);
    }
  }

  function cancel() {
    if (dirty && !confirm("Discard your unsaved changes?")) return;
    if (stored.current) onSaved(stored.current);
    else onCancel();
  }

  function shortcuts(e: KeyboardEvent) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void save();
    }
  }

  return (
    <form
      className="card resource-form"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        void save();
      }}
    >
      <div className="field-row">
        <label className="field">
          <span>Name</span>
          <input
            autoFocus={!resource && !startName}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={startOrg ? "e.g. How they hire" : "e.g. Deep Work"}
          />
        </label>
        <label className="field">
          <span>Link (optional)</span>
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" inputMode="url" />
        </label>
        {orgs.length > 0 && (
          <label className="field">
            <span>Organization (optional)</span>
            <select value={org} onChange={(e) => setOrg(e.target.value)}>
              <option value="">None</option>
              {org && !orgs.some((o) => o.slug === org) && <option value={org}>{org}</option>}
              {orgs.map((o) => (
                <option key={o.slug} value={o.slug}>
                  {o.name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <div className="field">
        <span>PDF or .md file (optional)</span>
        <div className="resource-file-pick">
          {(picked || kept) && (
            <span className="resource-file-name">
              <Icon name="file" size={16} />
              <span className="min0">{picked?.name ?? kept?.name}</span>
              <button
                type="button"
                className="icon-btn"
                title={picked ? "Don’t add this file" : "Remove the file"}
                onClick={removeFile}
                disabled={busy}
              >
                <Icon name="x" size={14} />
              </button>
            </span>
          )}
          <button type="button" className="btn small" onClick={() => ownFile.current?.click()} disabled={busy}>
            <Icon name="upload" size={14} /> {picked || kept ? "Choose another" : "Choose a file"}
          </button>
          <input
            ref={ownFile}
            type="file"
            aria-label="PDF or .md file"
            accept=".pdf,.md,.markdown,application/pdf,text/markdown"
            hidden
            onChange={pickFile}
          />
        </div>
      </div>
      <div className="field">
        <span>
          <label htmlFor="resource-note" className="grow">
            Your note
          </label>
          <button type="button" className="btn ghost small" onClick={() => noteFile.current?.click()}>
            <Icon name="upload" size={14} /> Fill the note from a .md file
          </button>
          <input
            ref={noteFile}
            type="file"
            aria-label="Note from a .md file"
            accept=".md,.markdown,.txt,text/markdown"
            hidden
            onChange={importNote}
          />
        </span>
        <LinkTextarea
          id="resource-note"
          value={note}
          onChange={setNote}
          autoFocus={!!resource || !!startName}
          rows={16}
          spellCheck={false}
          placeholder={
            startOrg
              ? "What do you know about it? How do they work, who decides what?\n\nType [[ to link to a person, a document or another note."
              : "What is it about? Who told you about it?\n\nType [[ to link to a person, an organization or another resource."
          }
          onKeyDown={shortcuts}
        />
      </div>
      <p className="muted small resource-hint">
        Markdown works. Type <code>[[</code> to link to a profile, an organization or another resource, e.g.{" "}
        <code>[[Name]]</code> or <code>[[Name|shown text]]</code>. The advisor reads your note and the
        file; no AI model rewrites them.
      </p>
      {error && <p className="error-text">{error}</p>}
      <div className="actions">
        <button type="button" className="btn ghost" onClick={cancel} disabled={busy}>
          Cancel
        </button>
        <button className="btn primary" disabled={!name.trim() || busy || (!!resource && !dirty)}>
          <Icon name="check" size={15} /> {busy ? "Saving…" : resource ? "Save" : startOrg ? "Add" : "Add resource"}
        </button>
      </div>
    </form>
  );
}
