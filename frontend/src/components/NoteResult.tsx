import { isOrg } from "../subjects";
import type { NoteHit } from "../types";
import { timeAgo } from "../util";
import { Highlight } from "./Highlight";
import { Icon } from "./Icon";

/** One "In notes" row of the quick search: the kind of note, whose it is, and the line that mentions the words. */
export function NoteResult({ hit }: { hit: NoteHit }) {
  return (
    <>
      <span className={`kind-badge k-${hit.kind ?? "profile"}`}>
        <Icon name={hit.kind ?? (isOrg(hit.person) ? "org" : "user")} size={16} />
      </span>
      <span className="pr-text min0">
        <span className="qs-note-head truncate">
          <span className="pr-name">{hit.name}</span>
          <span className="qs-note-where"> · {hit.source_id ? hit.title || hit.source_id : "Profile"}</span>
        </span>
        <span className="qs-note-snippet">
          <Highlight text={hit.snippet} ranges={hit.ranges} />
        </span>
      </span>
      {hit.source_id && hit.date && (
        <span className="qs-note-date" title={new Date(hit.date).toLocaleString()}>
          {timeAgo(hit.date)}
        </span>
      )}
    </>
  );
}
