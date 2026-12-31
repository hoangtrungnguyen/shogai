import { useEffect, useRef, useState, type DragEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, ingest } from "../api";
import { Icon } from "../components/Icon";
import { LinkTextarea } from "../components/LinkTextarea";
import { ObservationEditor } from "../components/ObservationEditor";
import { PersonPicker } from "../components/PersonPicker";
import { VoiceRecorder, type Recording } from "../components/VoiceRecorder";
import { pastedFiles } from "../paste";
import { IS_MAC } from "../platform";
import { useJobs, usePeople, type TrackedJob } from "../state";
import { isOrg, orgRef, subjectPath } from "../subjects";
import type { SourceKind } from "../types";
import { fileKinds, formatBytes, formatDuration, KIND_META, linkKinds, uid } from "../util";

interface FileEntry {
  key: string;
  file: File;
  kind: SourceKind;
  options: SourceKind[];
  note: string;
  /** Object URLs: an image thumbnail, or the source of an audio player. */
  preview?: string;
  audio?: string;
  /** A voice memo recorded on this page, and its length. */
  recorded?: boolean;
  seconds?: number;
}

function revokeUrls(f: FileEntry) {
  if (f.preview) URL.revokeObjectURL(f.preview);
  if (f.audio) URL.revokeObjectURL(f.audio);
}

interface LinkEntry {
  key: string;
  url: string;
  kind: SourceKind;
  options: SourceKind[];
  note: string;
}

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

const PIPELINE: { kind: SourceKind; title: string; text: string }[] = [
  { kind: "image", title: "Images", text: "Gemini vision reads photos, screenshots and cards — scene, mood, visible text." },
  { kind: "text", title: "Personal thoughts", text: "Gemini extracts every fact, preference and feeling from your notes or chat exports." },
  { kind: "audio", title: "Voice memos", text: "Record one here or upload a recording: Gemini listens end-to-end and notes every fact and feeling." },
  { kind: "video", title: "Video", text: "Gemini watches end-to-end: key moments, quotes, tone." },
  { kind: "academic", title: "Academic papers", text: "Gemini reads the paper, then fact-checks its claims with Google Search." },
];

function StatusIcon({ status }: { status: string }) {
  if (status === "running") return <span className="spinner" />;
  if (status === "done") return <Icon name="check" size={16} className="ok" />;
  if (status === "error") return <Icon name="alert" size={16} className="bad" />;
  return <span className="dot idle" />;
}

function JobPanel({ job }: { job: TrackedJob }) {
  const [openItem, setOpenItem] = useState<string | null>(null);
  // Once the notes are saved, each consumed item knows its source note: its observations can be corrected.
  // (A job from before notes named their item: the notes follow the analysed items in order.)
  const sourceOf = (itemId: string): string | undefined => {
    const sources = job.result?.sources ?? [];
    const named = sources.find((s) => s.item === itemId);
    if (named || sources.some((s) => s.item)) return named?.id;
    const done = job.items.filter((i) => i.status === "done");
    return done.length === sources.length ? sources[done.findIndex((i) => i.id === itemId)]?.id : undefined;
  };
  return (
    <section className="card job-panel">
      <header className="job-panel-head">
        <div className="min0">
          <h3 className="truncate">{job.kind === "rebuild" ? "Rebuilding profile" : "Consuming"} · {job.personName}</h3>
          <p className="muted small">{job.status === "running" ? job.stage ?? "Starting…" : job.status === "done" ? "Done" : "Failed"}</p>
        </div>
        <StatusIcon status={job.status} />
      </header>
      {job.items.length > 0 && (
        <ol className="steps">
          {job.items.map((it) => (
            <li key={it.id} className={`step ${it.status}`}>
              <span className={`kind-badge k-${it.kind}`}>
                <Icon name={it.kind} size={16} />
              </span>
              <div className="min0 grow">
                <div className="truncate strong">{it.label}</div>
                <div className="muted small">
                  {it.status !== "done" ? (
                    it.message
                  ) : sourceOf(it.id) ? (
                    <>
                      {it.message} ·{" "}
                      <button
                        type="button"
                        className="link-btn obs-toggle"
                        aria-expanded={openItem === it.id}
                        title="See what the AI model observed, and correct it"
                        onClick={() => setOpenItem(openItem === it.id ? null : it.id)}
                      >
                        {it.observations ?? 0} observations <Icon name="edit" size={12} />
                      </button>
                    </>
                  ) : (
                    `${it.message} · ${it.observations ?? 0} observations`
                  )}
                </div>
                {it.status === "done" && it.aboutSubject === false && (
                  <div className="warn small">The AI model thinks this is not about {job.personName}.</div>
                )}
                {openItem === it.id && sourceOf(it.id) && (
                  <ObservationEditor slug={job.person} sourceId={sourceOf(it.id)!} personName={job.personName} />
                )}
              </div>
              <StatusIcon status={it.status} />
            </li>
          ))}
        </ol>
      )}
      {job.status === "running" && (
        <p className="stage">
          <span className="spinner" /> {job.stage ?? "Starting…"}
        </p>
      )}
      {job.status === "done" && job.result && (
        <div className="result">
          {job.result.changes.length > 0 && (
            <>
              <h4>What changed</h4>
              <ul>
                {job.result.changes.map((c, i) => (
                  <li key={i}>{c}</li>
                ))}
              </ul>
            </>
          )}
          {job.result.failed.length > 0 && (
            <p className="warn small">{job.result.failed.length} source(s) failed and were skipped.</p>
          )}
          <div className="result-actions">
            <Link className="btn primary" to={subjectPath(job.person)}>
              Open {job.personName}’s profile <Icon name="arrow" size={16} />
            </Link>
            {job.result.sources.length > 0 && (
              <Link
                className="btn"
                to={`${subjectPath(job.person)}/review?${new URLSearchParams({
                  job: job.id,
                  sources: job.result.sources.map((s) => s.id).join(","),
                })}`}
              >
                <Icon name="chat" size={16} /> Review &amp; correct with AI
              </Link>
            )}
          </div>
        </div>
      )}
      {job.status === "error" && <div className="banner error">{job.error}</div>}
    </section>
  );
}

/** What the organization menu has for one you don't have yet. */
const NEW_ORG = orgRef("");

const THOUGHTS = {
  person:
    "How did you meet? What do they care about? What's going on in their life? Birthdays, likes, sensitivities, promises… How do you feel about the relationship lately?",
  org: "What do they do, and what are they to you? Who do you know there? How do they work, what is new, what was agreed? Addresses, dates, prices…",
};

export function ConsumePage() {
  const [params, setParams] = useSearchParams();
  const { people, orgs, refresh } = usePeople();
  const { jobs, track } = useJobs();
  const [mode, setMode] = useState<"existing" | "new" | "org" | null>(null);
  const [personSlug, setPersonSlug] = useState(params.get("person") ?? ""); // a ref: an organization's is orgs/<slug>
  const [newName, setNewName] = useState("");
  const [newRel, setNewRel] = useState("");
  const [thoughts, setThoughts] = useState("");
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [links, setLinks] = useState<LinkEntry[]>([]);
  const [linkInput, setLinkInput] = useState("");
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [recording, setRecording] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const inputRef = useRef<HTMLInputElement>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const dropRef = useRef<HTMLDivElement>(null);
  const filesRef = useRef(files);
  filesRef.current = files;

  const effectiveMode = mode ?? (isOrg(personSlug) ? "org" : people.length ? "existing" : "new");
  const aboutOrg = effectiveMode === "org";
  const orgChoice = isOrg(personSlug) ? personSlug : orgs.length ? "" : NEW_ORG;
  const isNew = effectiveMode === "new" || (aboutOrg && orgChoice === NEW_ORG);
  // The one it is about, when they are here already.
  const chosen = isNew ? "" : aboutOrg ? orgChoice : isOrg(personSlug) ? "" : personSlug;
  const jobId = params.get("job");
  const job = jobs.find((j) => j.id === jobId);
  const recent = jobs.filter((j) => j.id !== jobId && j.kind !== "library").slice(0, 3);

  useEffect(() => {
    const p = params.get("person");
    if (!p) return;
    setPersonSlug(p);
    setMode(null); // as the ref says: a person or an organization
  }, [params]);

  useEffect(() => {
    if (jobId && !job) api.job(jobId).then(track).catch(() => undefined);
  }, [jobId, job, track]);

  useEffect(() => () => filesRef.current.forEach(revokeUrls), []);

  /** `asAudio`: picked as recordings, so a .webm starts as audio rather than video. */
  function addFiles(list: FileList | File[] | null, asAudio = false) {
    if (!list) return;
    const bad: string[] = [];
    const add: FileEntry[] = [];
    for (const file of Array.from(list)) {
      const kinds = fileKinds(file, asAudio);
      if (!kinds) {
        bad.push(file.name);
        continue;
      }
      add.push({
        key: uid(),
        file,
        ...kinds,
        note: "",
        preview: kinds.kind === "image" && !/\.hei[cf]$/i.test(file.name) ? URL.createObjectURL(file) : undefined,
        audio: kinds.kind === "audio" ? URL.createObjectURL(file) : undefined,
      });
    }
    setRejected(bad);
    setFiles((cur) => [...cur, ...add]);
  }

  function addRecording({ file, seconds }: Recording) {
    const entry: FileEntry = {
      key: uid(),
      file,
      kind: "audio",
      options: ["audio"],
      note: "",
      audio: URL.createObjectURL(file),
      recorded: true,
      seconds,
    };
    setFiles((cur) => [...cur, entry]);
  }

  function removeFile(key: string) {
    setFiles((cur) => {
      const f = cur.find((x) => x.key === key);
      if (f) revokeUrls(f);
      return cur.filter((x) => x.key !== key);
    });
  }

  function addLink() {
    const url = linkInput.trim();
    if (!url) return;
    const kinds = linkKinds(url);
    if (!kinds) {
      setError(`Not a valid http(s) link: ${url}`);
      return;
    }
    setError(undefined);
    setLinks((cur) => [...cur, { key: uid(), url, ...kinds, note: "" }]);
    setLinkInput("");
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragOver(false);
    addFiles(e.dataTransfer.files);
  }

  // On the document: with nothing focused, a paste never reaches the page's own elements.
  useEffect(() => {
    function onPaste(e: ClipboardEvent) {
      const pasted = pastedFiles(e, pageRef.current, dropRef.current);
      if (!pasted) return;
      e.preventDefault();
      addFiles(pasted);
    }
    document.addEventListener("paste", onPaste);
    return () => document.removeEventListener("paste", onPaste);
  }, []);

  const hasPerson = isNew ? !!newName.trim() : !!chosen;
  // A link typed in the box but not added with "Add" is consumed too, not silently dropped.
  const typedLink = linkInput.trim();
  const hasInput = !!thoughts.trim() || files.length > 0 || links.length > 0 || !!typedLink;

  async function submit() {
    const typedKinds = typedLink ? linkKinds(typedLink) : null;
    if (typedLink && !typedKinds) {
      setError(`Not a valid http(s) link: ${typedLink}`);
      return;
    }
    const allLinks = typedKinds ? [...links, { url: typedLink, kind: typedKinds.kind, note: "" }] : links;
    setBusy(true);
    setError(undefined);
    try {
      let slug = chosen;
      if (isNew) {
        const about = { name: newName.trim(), relationship: newRel.trim() };
        slug = aboutOrg ? (await api.createOrg(about)).ref : (await api.createPerson(about)).slug;
        await refresh();
        setMode(aboutOrg ? "org" : "existing");
        setPersonSlug(slug);
        setNewName("");
        setNewRel("");
      }
      const snapshot = await ingest(
        slug,
        thoughts,
        files.map((f) => ({ file: f.file, kind: f.kind, note: f.note, recorded: f.recorded })),
        allLinks.map((l) => ({ url: l.url, kind: l.kind, note: l.note })),
      );
      track(snapshot);
      setParams({ person: slug, job: snapshot.id });
      files.forEach(revokeUrls);
      setFiles([]);
      setLinks([]);
      setLinkInput("");
      setThoughts("");
      setRejected([]);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const selected = (aboutOrg ? orgs : people).find((s) => (s.ref ?? s.slug) === chosen);

  return (
    <div className="page consume" ref={pageRef}>
      <header className="page-head">
        <div>
          <h1>Consume</h1>
          <p className="sub">Feed Shōgai what you know. Gemini analyzes each source and updates one Markdown profile.</p>
        </div>
        <Link className="btn" to="/consume/folder" title="One folder per person, out of a folder of loose files">
          <Icon name="users" size={16} /> Sort a folder…
        </Link>
      </header>

      <div className="consume-grid">
        <div className="consume-form">
          <section className="card step-card">
            <h2>
              <span className="step-no">1</span> Who is this about?
            </h2>
            <div className="segmented">
              <button type="button" className={effectiveMode === "existing" ? "active" : ""} disabled={!people.length} onClick={() => setMode("existing")}>
                Someone in my circle
              </button>
              <button type="button" className={effectiveMode === "new" ? "active" : ""} onClick={() => setMode("new")}>
                Someone new
              </button>
              <button type="button" className={aboutOrg ? "active" : ""} onClick={() => setMode("org")}>
                An organization
              </button>
            </div>
            {aboutOrg && orgs.length > 0 && (
              <label className="field">
                <span>Organization</span>
                <select value={orgChoice} onChange={(e) => setPersonSlug(e.target.value)}>
                  <option value="">Choose an organization…</option>
                  {orgs.map((org) => (
                    <option key={org.ref} value={org.ref}>
                      {org.name}
                    </option>
                  ))}
                  <option value={NEW_ORG}>+ New organization</option>
                </select>
                {selected?.summary && <small className="muted">{selected.summary}</small>}
              </label>
            )}
            {effectiveMode === "existing" && (
              <div className="field">
                <span>Person</span>
                <PersonPicker
                  value={chosen}
                  onChange={setPersonSlug}
                  label="Person"
                  placeholder="Choose a person: type a name or nickname…"
                />
                {selected?.summary && <small className="muted">{selected.summary}</small>}
              </div>
            )}
            {isNew && (
              <div className="field-row">
                <label className="field">
                  <span>Name</span>
                  <input
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder={aboutOrg ? "e.g. Harbor Labs" : "e.g. Linh Trần"}
                  />
                </label>
                <label className="field">
                  <span>{aboutOrg ? "What it is to you" : "Relationship to you"}</span>
                  <input
                    value={newRel}
                    onChange={(e) => setNewRel(e.target.value)}
                    placeholder={aboutOrg ? "e.g. my employer, a client" : "e.g. college friend"}
                  />
                </label>
              </div>
            )}
          </section>

          <section className="card step-card">
            <h2>
              <span className="step-no">2</span> What do you know?
            </h2>
            <div className="field">
              <span>
                <Icon name="text" size={15} /> <label htmlFor="thoughts">Personal thoughts</label>
                <span className="field-hint">
                  Type <code>[[</code> to link to a person, an organization or a resource.
                </span>
              </span>
              <LinkTextarea
                id="thoughts"
                rows={6}
                value={thoughts}
                onChange={setThoughts}
                placeholder={THOUGHTS[aboutOrg ? "org" : "person"]}
              />
            </div>

            <div className="field">
              <span>
                <Icon name="audio" size={15} /> Voice memo
                <span className="field-hint">Rather say it? Record your thoughts, or add a voice message or call recording.</span>
              </span>
              <VoiceRecorder
                onRecorded={addRecording}
                onUpload={(list) => addFiles(list, true)}
                onActive={setRecording}
                disabled={busy}
              />
            </div>

            <div
              ref={dropRef}
              className={`dropzone ${dragOver ? "over" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={onDrop}
              onClick={() => inputRef.current?.click()}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
            >
              <Icon name="upload" size={26} />
              <strong>Drop photos, videos, voice memos, papers or text files</strong>
              <span className="muted small">click to browse · or point here and paste an image ({IS_MAC ? "⌘V" : "Ctrl+V"})</span>
              <input
                ref={inputRef}
                type="file"
                multiple
                hidden
                accept="image/*,video/*,audio/*,.heic,.heif,.pdf,.txt,.md,.markdown,.csv,.tsv,.json,.html,.htm,.srt,.vtt,.xml,.yaml,.yml,.rtf,.log"
                onChange={(e) => {
                  addFiles(e.target.files);
                  e.target.value = "";
                }}
              />
            </div>
            {rejected.length > 0 && <p className="warn small">Unsupported, skipped: {rejected.join(", ")}</p>}

            {files.length > 0 && (
              <ul className="file-list">
                {files.map((f) => (
                  <li key={f.key} className="file-row">
                    {f.preview ? (
                      <img className="thumb" src={f.preview} alt="" />
                    ) : (
                      <span className={`kind-badge k-${f.kind}`}>
                        <Icon name={f.kind} size={18} />
                      </span>
                    )}
                    <div className="grow min0">
                      <div className="row gap-s">
                        <span className="truncate strong">{f.file.name}</span>
                        <span className="muted small nowrap">
                          {f.seconds !== undefined && `${formatDuration(f.seconds)} · `}
                          {formatBytes(f.file.size)}
                        </span>
                      </div>
                      {f.audio && f.kind === "audio" && <audio className="file-audio" src={f.audio} controls preload="metadata" />}
                      <input
                        className="note-input"
                        placeholder="Context for Gemini (optional): who, when, where…"
                        value={f.note}
                        onChange={(e) => setFiles((cur) => cur.map((x) => (x.key === f.key ? { ...x, note: e.target.value } : x)))}
                      />
                    </div>
                    {f.options.length > 1 ? (
                      <select
                        className="kind-select"
                        value={f.kind}
                        onChange={(e) =>
                          setFiles((cur) => cur.map((x) => (x.key === f.key ? { ...x, kind: e.target.value as SourceKind } : x)))
                        }
                      >
                        {f.options.map((o) => (
                          <option key={o} value={o}>
                            {o === "text" ? "Document" : KIND_META[o].label}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className={`kind-chip k-${f.kind}`}>{KIND_META[f.kind].label}</span>
                    )}
                    <button type="button" className="icon-btn" title="Remove" onClick={() => removeFile(f.key)}>
                      <Icon name="x" size={15} />
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <label className="field">
              <span>
                <Icon name="link" size={15} /> Links — YouTube videos, paper URLs (arXiv, DOI, PDF), web pages
              </span>
              <div className="row gap-s">
                <input
                  value={linkInput}
                  onChange={(e) => setLinkInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addLink();
                    }
                  }}
                  placeholder="https://…"
                />
                <button type="button" className="btn" onClick={addLink} disabled={!linkInput.trim()}>
                  Add
                </button>
              </div>
            </label>
            {links.length > 0 && (
              <ul className="file-list">
                {links.map((l) => (
                  <li key={l.key} className="file-row">
                    <span className={`kind-badge k-${l.kind}`}>
                      <Icon name={l.kind} size={18} />
                    </span>
                    <div className="grow min0">
                      <div className="truncate strong">{l.url}</div>
                      <input
                        className="note-input"
                        placeholder="Context for Gemini (optional)"
                        value={l.note}
                        onChange={(e) => setLinks((cur) => cur.map((x) => (x.key === l.key ? { ...x, note: e.target.value } : x)))}
                      />
                    </div>
                    <select
                      className="kind-select"
                      value={l.kind}
                      onChange={(e) => setLinks((cur) => cur.map((x) => (x.key === l.key ? { ...x, kind: e.target.value as SourceKind } : x)))}
                    >
                      {l.options.map((o) => (
                        <option key={o} value={o}>
                          {o === "text" ? "Web page" : KIND_META[o].label}
                        </option>
                      ))}
                    </select>
                    <button type="button" className="icon-btn" title="Remove" onClick={() => setLinks((cur) => cur.filter((x) => x.key !== l.key))}>
                      <Icon name="x" size={15} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {error && <div className="banner error">{error}</div>}
          <div className="submit-row">
            <span className="muted small">
              {recording
                ? "Stop the recording to add it"
                : `${files.length + links.length + (thoughts.trim() ? 1 : 0) + (typedLink ? 1 : 0)} source(s) ready`}
            </span>
            <button
              type="button"
              className="btn primary big"
              disabled={!hasPerson || !hasInput || busy || recording}
              onClick={submit}
            >
              <Icon name="sparkle" size={18} /> {busy ? "Uploading…" : "Consume"}
            </button>
          </div>
        </div>

        <aside className="consume-side">
          {job ? (
            <JobPanel job={job} />
          ) : (
            <section className="card how">
              <h3>How Shōgai consumes</h3>
              <ul className="how-list">
                {PIPELINE.map((p) => (
                  <li key={p.kind}>
                    <span className={`kind-badge k-${p.kind}`}>
                      <Icon name={p.kind} size={16} />
                    </span>
                    <div>
                      <strong>{p.title}</strong>
                      <p className="muted small">{p.text}</p>
                    </div>
                  </li>
                ))}
              </ul>
              <p className="muted small">
                Each source becomes a note in <code>sources/</code>; Gemini then merges them into{" "}
                <code>profile.md</code>, citing every fact like <span className="cite static">s3</span>.
              </p>
            </section>
          )}
          {recent.length > 0 && (
            <section className="recent-jobs">
              <h4 className="muted small">Recent activity</h4>
              {recent.map((j) => (
                <button key={j.id} type="button" className="recent-job" onClick={() => setParams({ person: j.person, job: j.id })}>
                  <StatusIcon status={j.status} />
                  <span className="truncate">{j.personName}</span>
                  <span className="muted small">{j.items.length} sources</span>
                </button>
              ))}
            </section>
          )}
        </aside>
      </div>
    </div>
  );
}
