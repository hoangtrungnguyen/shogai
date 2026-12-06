import type { ChatMessage } from "./types";

/**
 * What the review agent sees of an earlier message: an answer's text plus the edits it made with tools,
 * marking those the user undid, so the next answer knows the current state of the data.
 */
export function forModel(m: ChatMessage): string {
  if (m.role !== "assistant" || !m.changes?.length) return m.content;
  const lines = m.changes.map((c) => {
    const diff = c.old || c.new ? `: "${c.old}" → "${c.new}"` : "";
    return `- ${c.label}${diff}${c.undone ? " (UNDONE by the user)" : ""}`;
  });
  return `${m.content}\n\n[Edits made with tools in this answer]\n${lines.join("\n")}`;
}

export interface DiffView {
  old: string;
  new: string;
  /** Unchanged lines left out before and after the shown part. */
  before: number;
  after: number;
}

/** Drop the lines a replacement kept as they were, so a big edit shows only what changed. */
export function trimDiff(oldText: string, newText: string): DiffView {
  const a = oldText.split("\n");
  const b = newText.split("\n");
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let end = 0;
  while (end < a.length - start && end < b.length - start && a[a.length - 1 - end] === b[b.length - 1 - end]) end++;
  return {
    old: a.slice(start, a.length - end).join("\n").trim(),
    new: b.slice(start, b.length - end).join("\n").trim(),
    before: start,
    after: end,
  };
}

/** Sources saved within this long of the newest one came from the same consume. */
const BATCH_WINDOW_MS = 2 * 60 * 1000;

/** The ids of the sources the latest consume added (oldest first): what "Review AI analysis" opens. */
export function latestBatch(sources: { id: string; created: string }[]): string[] {
  const times = sources.map((s) => Date.parse(s.created)).filter((t) => !Number.isNaN(t));
  if (!times.length) return [];
  const newest = Math.max(...times);
  return sources
    .filter((s) => newest - Date.parse(s.created) <= BATCH_WINDOW_MS)
    .sort((a, b) => Date.parse(a.created) - Date.parse(b.created) || Number(a.id.slice(1)) - Number(b.id.slice(1)))
    .map((s) => s.id);
}
