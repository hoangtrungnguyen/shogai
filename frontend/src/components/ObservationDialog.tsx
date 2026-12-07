import { useEffect, useRef } from "react";
import { imageUrl, mediaUrl } from "../api";
import type { SourceRecord } from "../types";
import { KIND_META } from "../util";
import { Icon } from "./Icon";
import { ObservationEditor } from "./ObservationEditor";

/** A stored photo / recording beside what the AI model observed in it, to correct. */
export function ObservationDialog({
  slug,
  source,
  personName,
  onChanged,
  onClose,
}: {
  slug: string;
  source: SourceRecord;
  personName?: string;
  onChanged?: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const dirtyRef = useRef(false);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  const close = () => {
    if (dirtyRef.current && !confirm("Drop the corrections you have not saved?")) return;
    ref.current?.close(); // fires `close`, which calls onClose
  };

  const media = source.media;
  let preview = null;
  if (media && source.kind === "image") preview = <img src={imageUrl(slug, media)} alt={source.original ?? source.title} />;
  else if (media && source.kind === "video") preview = <video src={mediaUrl(slug, media)} controls preload="metadata" />;
  else if (media && source.kind === "audio") preview = <audio src={mediaUrl(slug, media)} controls preload="metadata" />;

  return (
    <dialog
      ref={ref}
      className={`fu-dialog obs-dialog ${preview ? "with-media" : ""}`}
      aria-labelledby="obs-heading"
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault(); // Esc: ask first when there are unsaved corrections
        close();
      }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close(); // a click on the backdrop
      }}
    >
      <div className="fu-panel">
        <header className="fu-head">
          <div className="min0">
            <h2 id="obs-heading" className="truncate">
              <span className="cite static">{source.id}</span> {source.title}
            </h2>
            <p className="muted small truncate">
              {KIND_META[source.kind]?.label ?? source.kind}
              {source.original ? ` · ${source.original}` : ""}
            </p>
          </div>
          <button type="button" className="icon-btn tiny" onClick={close} title="Close (esc)" aria-label="Close">
            <Icon name="x" size={16} />
          </button>
        </header>
        <div className="obs-dialog-body">
          {preview && (
            <div className={`obs-media k-${source.kind}`}>
              {media && source.kind === "image" ? (
                <a href={mediaUrl(slug, media)} target="_blank" rel="noreferrer" title="Open the original">
                  {preview}
                </a>
              ) : (
                preview
              )}
            </div>
          )}
          <ObservationEditor
            slug={slug}
            sourceId={source.id}
            personName={personName}
            onChanged={onChanged}
            onDirty={(d) => {
              dirtyRef.current = d;
            }}
          />
        </div>
      </div>
    </dialog>
  );
}
