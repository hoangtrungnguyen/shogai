import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { api, streamReview } from "../api";
import {
  blankObservation,
  categoriesFor,
  categoryLabel,
  CERTAINTIES,
  diffObservations,
  isEmptyDiff,
  type Observation,
  profileUpdateRequest,
  sameObservation,
} from "../observations";
import { usePeople } from "../state";
import { isOrg, shortName } from "../subjects";
import type { Correction, SourceObservations } from "../types";
import { unlinked } from "../wikiLinks";
import { ChangeCard } from "./ChangeCard";
import { Icon } from "./Icon";
import { LinkTextarea } from "./LinkTextarea";
import { Markdown } from "./Markdown";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

interface Row {
  key: string;
  /** Index in the saved list; none for an observation added here. */
  from?: number;
  obs: Observation;
}

/** After a save: the user's edit of the note, then the review agent bringing the profile in line. */
interface ProfileRun {
  sourceChange: Correction;
  request: string;
  status: "running" | "done" | "error";
  tools: string[];
  text: string;
  changes: Correction[];
  error?: string;
}

let nextKey = 0;
const toRows = (list: Observation[]): Row[] => list.map((obs, i) => ({ key: `o${nextKey++}`, from: i, obs }));

function ObservationForm({
  value,
  categories,
  onDone,
  onCancel,
}: {
  value: Observation;
  /** What it can be filed under, with their labels. */
  categories: Record<string, string>;
  onDone: (o: Observation) => void;
  onCancel: () => void;
}) {
  const [o, setO] = useState(value);
  const set = <K extends keyof Observation>(key: K, v: Observation[K]) => setO((cur) => ({ ...cur, [key]: v }));
  const custom = !(o.category in categories);
  const statementId = useId();
  return (
    <form
      className="obs-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (o.statement.trim()) onDone({ ...o, when: o.when?.trim() || null });
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation(); // keep a surrounding dialog open
          e.preventDefault();
          onCancel();
        }
      }}
    >
      <div className="field">
        <span>
          <label htmlFor={statementId}>Statement</label>
        </span>
        <LinkTextarea
          id={statementId}
          rows={2}
          autoFocus
          value={o.statement}
          placeholder="One fact about them, as a full sentence. Type [[ to link to someone or a resource."
          onChange={(text) => set("statement", text)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit();
          }}
        />
      </div>
      <label className="field">
        <span>Evidence</span>
        <input
          value={o.evidence}
          placeholder="What shows it: a quote, a visual detail, “I know her”…"
          onChange={(e) => set("evidence", e.target.value)}
        />
      </label>
      <div className="field-row">
        <label className="field">
          <span>Category</span>
          <select value={o.category} onChange={(e) => set("category", e.target.value)}>
            {Object.entries(categories).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
            {custom && <option value={o.category}>{categoryLabel(o.category)}</option>}
          </select>
        </label>
        <label className="field">
          <span>Certainty</span>
          <select value={o.certainty} onChange={(e) => set("certainty", e.target.value as Observation["certainty"])}>
            {CERTAINTIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>When</span>
          <input value={o.when ?? ""} placeholder="e.g. 2024-06" onChange={(e) => set("when", e.target.value)} />
        </label>
        <label className="field check">
          <input type="checkbox" checked={o.sensitive} onChange={(e) => set("sensitive", e.target.checked)} />
          <span>Sensitive</span>
        </label>
      </div>
      <div className="actions">
        <button type="button" className="btn ghost small" onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className="btn small" disabled={!o.statement.trim()}>
          <Icon name="check" size={14} /> Done
        </button>
      </div>
    </form>
  );
}

/**
 * The observations the AI model made from one source, to correct by hand: edit, delete or add, then save.
 * Saving rewrites the source note (undoable) and asks the review agent to bring the profile in line.
 */
export function ObservationEditor({
  slug,
  sourceId,
  personName,
  onChanged,
  onDirty,
}: {
  slug: string;
  sourceId: string;
  personName?: string;
  /** The note or the profile changed (saved, undone, profile updated). */
  onChanged?: () => void;
  /** There are edits not saved yet (to ask before closing). */
  onDirty?: (dirty: boolean) => void;
}) {
  const { refresh: refreshPeople } = usePeople();
  const [data, setData] = useState<SourceObservations>();
  const [rows, setRows] = useState<Row[]>([]);
  const [editing, setEditing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [run, setRun] = useState<ProfileRun | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;

  const load = useCallback(async () => {
    try {
      const d = await api.observations(slug, sourceId);
      setData(d);
      setRows(toRows(d.observations));
      setEditing(null);
      setError(undefined);
    } catch (e) {
      setError(errMsg(e));
    }
  }, [slug, sourceId]);

  useEffect(() => {
    setData(undefined);
    setRows([]);
    setRun(null);
    void load();
  }, [load]);
  useEffect(() => () => abortRef.current?.abort(), []);

  const saved = data?.observations ?? [];
  const diff = useMemo(() => diffObservations(saved, rows), [saved, rows]);
  const dirty = !isEmptyDiff(diff) || rows.some((r, i) => r.from !== i); // reordering counts too
  const pending = dirty || editing !== null;
  useEffect(() => {
    onDirty?.(pending);
  }, [pending, onDirty]);
  const profileName = personName ? `${shortName(slug, personName)}’s profile` : "the profile";

  const changed = useCallback(() => {
    onChangedRef.current?.();
    void refreshPeople();
  }, [refreshPeople]);

  const updateProfile = useCallback(
    async (sourceChange: Correction, request: string) => {
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setRun({ sourceChange, request, status: "running", tools: [], text: "", changes: [] });
      const patch = (fn: (r: ProfileRun) => ProfileRun) => setRun((cur) => (cur ? fn(cur) : cur));
      let failed: string | undefined;
      try {
        const body = { messages: [{ role: "user", content: request }], sources: [sourceId] };
        for await (const ev of streamReview(slug, body, ctrl.signal)) {
          if (ev.type === "text") patch((r) => ({ ...r, text: r.text + ev.delta }));
          else if (ev.type === "tool") patch((r) => ({ ...r, tools: [...r.tools, ev.label] }));
          else if (ev.type === "change") patch((r) => ({ ...r, changes: [...r.changes, ev.change] }));
          else if (ev.type === "error") failed = ev.message;
        }
      } catch (e) {
        if ((e as Error).name === "AbortError") return;
        failed = errMsg(e);
      }
      patch((r) => ({ ...r, status: failed ? "error" : "done", error: failed }));
      changed();
    },
    [slug, sourceId, changed],
  );

  async function save() {
    setBusy(true);
    setError(undefined);
    const request = profileUpdateRequest(sourceId, diff);
    try {
      const res = await api.saveObservations(slug, sourceId, rows.map((r) => r.obs));
      setData(res);
      setRows(toRows(res.observations));
      if (res.change) {
        changed();
        void updateProfile(res.change, request);
      }
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  async function undo(change: Correction) {
    const done = await api.undoCorrection(change.id);
    setRun((cur) =>
      cur && {
        ...cur,
        sourceChange: cur.sourceChange.id === change.id ? { ...cur.sourceChange, undone: done.undone } : cur.sourceChange,
        changes: cur.changes.map((c) => (c.id === change.id ? { ...c, undone: done.undone } : c)),
      },
    );
    if (change.id === run?.sourceChange.id) await load();
    changed();
  }

  function commit(key: string, obs: Observation) {
    setRows((cur) => cur.map((r) => (r.key === key ? { ...r, obs } : r)));
    setEditing(null);
  }

  function cancel(key: string) {
    // A new observation left without a statement goes away again.
    setRows((cur) => cur.filter((r) => r.key !== key || r.from !== undefined || r.obs.statement.trim()));
    setEditing(null);
  }

  function add() {
    const row: Row = { key: `o${nextKey++}`, obs: blankObservation() };
    setRows((cur) => [...cur, row]);
    setEditing(row.key);
  }

  if (!data)
    return (
      <div className="obs-editor">
        {error ? <p className="error-text">{error}</p> : <p className="muted small">Loading observations…</p>}
      </div>
    );

  const changes = diff.removed.length + diff.changed.length + diff.added.length;
  return (
    <div className="obs-editor">
      <div className="obs-head">
        <h3>
          Observations <span className="muted">· {rows.length}</span>
        </h3>
        {data.corrected && <span className="obs-badge" title="You corrected these by hand">corrected {data.corrected}</span>}
      </div>
      <p className="muted small">
        What the AI model read in <span className="cite static">{sourceId}</span>. Click one to correct it; the
        profile is updated to match when you save.
      </p>

      {rows.length ? (
        <ol className="obs-list">
          {rows.map((r) => {
            const original = r.from !== undefined ? saved[r.from] : undefined;
            const edited = !original || !sameObservation(original, r.obs);
            if (editing === r.key)
              return (
                <li key={r.key} className="obs-row editing">
                  <ObservationForm
                    value={r.obs}
                    categories={categoriesFor(isOrg(slug))}
                    onDone={(o) => commit(r.key, o)}
                    onCancel={() => cancel(r.key)}
                  />
                </li>
              );
            return (
              <li key={r.key} className={`obs-row ${edited ? "edited" : ""}`}>
                <button
                  type="button"
                  className="obs-main"
                  onClick={() => setEditing(r.key)}
                  disabled={editing !== null || busy}
                  title="Correct this observation"
                >
                  <span className="obs-meta">
                    <span className="obs-cat">{categoryLabel(r.obs.category)}</span>
                    <span className={`obs-cert c-${r.obs.certainty}`}>{r.obs.certainty}</span>
                    {r.obs.when && <span>{r.obs.when}</span>}
                    {r.obs.sensitive && <span title="Sensitive">🔒</span>}
                    {edited && <span className="obs-flag">{original ? "edited" : "new"}</span>}
                  </span>
                  <span className="obs-statement">{unlinked(r.obs.statement)}</span>
                  {r.obs.evidence && <span className="obs-evidence">Evidence: {unlinked(r.obs.evidence)}</span>}
                </button>
                <span className="obs-row-actions">
                  <button
                    type="button"
                    className="icon-btn"
                    title="Edit"
                    aria-label="Edit observation"
                    disabled={editing !== null || busy}
                    onClick={() => setEditing(r.key)}
                  >
                    <Icon name="edit" size={15} />
                  </button>
                  <button
                    type="button"
                    className="icon-btn danger"
                    title="Delete: it is wrong"
                    aria-label="Delete observation"
                    disabled={editing !== null || busy}
                    onClick={() => setRows((cur) => cur.filter((x) => x.key !== r.key))}
                  >
                    <Icon name="trash" size={15} />
                  </button>
                </span>
              </li>
            );
          })}
        </ol>
      ) : (
        <p className="muted small obs-empty">No observations{saved.length ? " left — saving removes them all." : "."}</p>
      )}

      {diff.removed.length > 0 && (
        <ul className="obs-removed">
          {diff.removed.map((o, i) => (
            <li key={i}>
              <del>{unlinked(o.statement)}</del>
              <button
                type="button"
                className="link-btn small"
                disabled={editing !== null || busy}
                onClick={() => {
                  const from = saved.indexOf(o);
                  setRows((cur) => {
                    const at = cur.findIndex((x) => x.from !== undefined && x.from > from);
                    const row = { key: `o${nextKey++}`, from, obs: o };
                    return at < 0 ? [...cur, row] : [...cur.slice(0, at), row, ...cur.slice(at)];
                  });
                }}
              >
                Restore
              </button>
            </li>
          ))}
        </ul>
      )}

      {error && <p className="error-text">{error}</p>}

      <div className="obs-foot">
        <button type="button" className="btn ghost small" onClick={add} disabled={editing !== null || busy}>
          <Icon name="plus" size={14} /> Add observation
        </button>
        {dirty && (
          <span className="obs-save">
            <span className="muted small">
              {changes || 1} unsaved change{changes === 1 ? "" : "s"}
            </span>
            <button
              type="button"
              className="btn ghost small"
              disabled={busy}
              onClick={() => {
                setRows(toRows(saved));
                setEditing(null);
              }}
            >
              Discard
            </button>
            <button type="button" className="btn primary small" disabled={busy || editing !== null} onClick={save}>
              <Icon name="check" size={14} /> {busy ? "Saving…" : "Save & update profile"}
            </button>
          </span>
        )}
      </div>

      {run && (
        <div className="obs-run">
          <ChangeCard change={run.sourceChange} onUndo={undo} />
          {run.status === "running" && (
            <p className="obs-progress muted small">
              <span className="spinner" /> Updating {profileName}
              {run.tools.length ? ` · ${run.tools[run.tools.length - 1]}` : "…"}
            </p>
          )}
          {run.text.trim() && (
            <div className="obs-answer">
              <Markdown text={run.text} slug={slug} />
            </div>
          )}
          {run.changes.map((c) => (
            <ChangeCard key={c.id} change={c} onUndo={undo} />
          ))}
          {run.status === "error" && (
            <div className="banner error small">
              <span className="grow">The note is saved, but updating the profile failed: {run.error}</span>
              <button type="button" className="btn small" onClick={() => void updateProfile(run.sourceChange, run.request)}>
                <Icon name="refresh" size={14} /> Retry
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
