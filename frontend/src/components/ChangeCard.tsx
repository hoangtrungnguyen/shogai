import { useMemo, useState } from "react";
import { trimDiff } from "../review";
import type { Correction } from "../types";
import { Icon } from "./Icon";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** One edit of the stored data (by the review agent, or the user's own correction), with its diff and Undo. */
export function ChangeCard({ change, onUndo }: { change: Correction; onUndo: (c: Correction) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const showDiff = change.kind === "profile" || change.kind === "source";
  const diff = useMemo(() => (showDiff ? trimDiff(change.old, change.new) : null), [showDiff, change.old, change.new]);
  return (
    <div className={`change-card ${change.undone ? "undone" : ""}`}>
      <div className="change-head">
        <Icon name={change.kind === "remove" ? "trash" : change.kind === "note" ? "text" : "edit"} size={14} />
        <span className="grow strong">{change.label}</span>
        {change.undone ? (
          <span className="muted small">undone</span>
        ) : (
          <button
            type="button"
            className="btn ghost small"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError(undefined);
              try {
                await onUndo(change);
              } catch (e) {
                setError(errMsg(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            <Icon name="back" size={13} /> {busy ? "Undoing…" : "Undo"}
          </button>
        )}
      </div>
      {showDiff && diff && (
        <div className="diff">
          {diff.before > 0 && <span className="muted">… {diff.before} unchanged line{diff.before === 1 ? "" : "s"}</span>}
          {diff.old && <del>{diff.old}</del>}
          {diff.new && <ins>{diff.new}</ins>}
          {diff.after > 0 && <span className="muted">… {diff.after} unchanged line{diff.after === 1 ? "" : "s"}</span>}
        </div>
      )}
      {change.kind === "note" && change.new && <div className="diff"><ins>{change.new}</ins></div>}
      {change.kind === "remove" && change.old && <div className="diff"><del>{change.old}</del></div>}
      {error && <p className="warn small">{error}</p>}
    </div>
  );
}
