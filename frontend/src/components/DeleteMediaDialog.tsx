import { useEffect, useRef, useState } from "react";
import { api, imageUrl } from "../api";
import { citationLoss } from "../citations";
import type { MediaFile, SourceRecord, SourceObservations } from "../types";
import { formatBytes, KIND_META } from "../util";
import { Icon } from "./Icon";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
export const displayName = (name: string) => name.replace(/^\d{8}-\d{6}-[0-9a-f]{4}-/, "");

/** Asks before deleting a stored file, listing everything that goes with it. */
export function DeleteMediaDialog({
  slug,
  file,
  sources,
  profileBody,
  isAvatar,
  onDeleted,
  onClose,
}: {
  slug: string;
  file: MediaFile;
  /** The source notes made from the file: deleted with it. */
  sources: SourceRecord[];
  profileBody: string;
  isAvatar: boolean;
  onDeleted: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [details, setDetails] = useState<Record<string, SourceObservations | null>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  const idKey = sources.map((s) => s.id).join(",");
  useEffect(() => {
    for (const s of sources)
      api
        .observations(slug, s.id)
        .then((d) => setDetails((cur) => ({ ...cur, [s.id]: d })))
        .catch(() => setDetails((cur) => ({ ...cur, [s.id]: null })));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a new array each render; the ids are what count
  }, [slug, idKey]);

  const close = () => ref.current?.close(); // fires `close`, which calls onClose
  const ids = sources.map((s) => s.id);
  const loss = citationLoss(profileBody, ids);
  const cites = ids.map((id) => `[${id}]`).join(", ");
  const isImage = /\.(jpe?g|png|webp|gif|heic|heif)$/i.test(file.name);

  async function remove() {
    setBusy(true);
    setError(undefined);
    try {
      await api.deleteMedia(slug, file.name);
      onDeleted();
      close();
    } catch (e) {
      setError(errMsg(e));
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={ref}
      className="fu-dialog del-dialog"
      aria-labelledby="del-heading"
      onClose={onClose}
      onCancel={(e) => {
        if (busy) e.preventDefault();
      }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) close(); // a click on the backdrop
      }}
    >
      <div className="fu-panel">
        <header className="fu-head">
          <h2 id="del-heading" className="min0 truncate">
            Delete {displayName(file.name)}?
          </h2>
          <button type="button" className="icon-btn tiny" onClick={close} disabled={busy} title="Close (esc)" aria-label="Close">
            <Icon name="x" size={16} />
          </button>
        </header>
        <div className="fu-body">
          <p className="muted small">You will lose:</p>
          <ul className="del-losses">
            <li>
              {isImage ? (
                <img className="del-thumb" src={imageUrl(slug, file.path)} alt="" />
              ) : (
                <span className="kind-badge k-text">
                  <Icon name="file" size={16} />
                </span>
              )}
              <span>
                <strong>The file</strong> <span className="muted">· {formatBytes(file.size)}</span>
              </span>
            </li>
            {sources.map((s) => {
              const d = details[s.id];
              return (
                <li key={s.id}>
                  <span className={`kind-badge k-${s.kind}`}>
                    <Icon name={s.kind} size={16} />
                  </span>
                  <span>
                    <strong>
                      Source <span className="cite static">{s.id}</span> {s.title}
                    </strong>
                    <span className="block muted small">
                      The AI model’s {KIND_META[s.kind]?.label.toLowerCase() ?? s.kind} analysis
                      {d === undefined
                        ? "…"
                        : d === null
                          ? ""
                          : `: summary and ${plural(d.observations.length, "observation")}`}
                      {d?.corrected ? `, including your corrections of ${d.corrected}` : ""}.
                    </span>
                  </span>
                </li>
              );
            })}
            {sources.length > 0 && (
              <li>
                <span className="kind-badge k-text">
                  <Icon name="text" size={16} />
                </span>
                <span>
                  <strong>
                    {loss.lines
                      ? `Support for ${plural(loss.lines, "line")} of the profile`
                      : "No profile line cites it"}
                  </strong>
                  {loss.lines > 0 && (
                    <span className="block muted small">
                      {loss.only
                        ? `${plural(loss.only, "line")} cite${loss.only === 1 ? "s" : ""} only ${cites}: rebuild the profile afterwards to drop ${loss.only === 1 ? "it" : "them"}. `
                        : ""}
                      {loss.lines > loss.only
                        ? `${plural(loss.lines - loss.only, "line")} keep${loss.lines - loss.only === 1 ? "s" : ""} other sources.`
                        : ""}
                    </span>
                  )}
                </span>
              </li>
            )}
            {isAvatar && (
              <li>
                <span className="kind-badge k-image">
                  <Icon name="user" size={16} />
                </span>
                <span>
                  <strong>The profile picture</strong>
                  <span className="block muted small">The profile shows initials until you choose another.</span>
                </span>
              </li>
            )}
          </ul>
          <p className="muted small">
            Everything moves to <code>data/.trash</code>; the app has no undo for it.
          </p>
          {error && <p className="error-text">{error}</p>}
        </div>
        <footer className="fu-foot del-foot">
          <button type="button" className="btn ghost" onClick={close} disabled={busy} autoFocus>
            Cancel
          </button>
          <button type="button" className="btn primary del-confirm" onClick={remove} disabled={busy}>
            <Icon name="trash" size={15} /> {busy ? "Deleting…" : sources.length > 1 ? "Delete file and sources" : sources.length ? "Delete file and source" : "Delete file"}
          </button>
        </footer>
      </div>
    </dialog>
  );
}
