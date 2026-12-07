/** Citations like [s3] or [s1, s4] in a profile body (the same pattern Markdown.tsx links). */
const CITE_RE = /\[\s*(s\d+(?:\s*[,;]\s*s\d+)*)\s*\]/gi;

export interface CitationLoss {
  /** Lines of the profile that cite any of the sources. */
  lines: number;
  /** Of those, lines that cite nothing else: they lose their only support. */
  only: number;
}

/** What the profile loses when these sources go: the lines that cite them, and those citing only them. */
export function citationLoss(body: string, sourceIds: string[]): CitationLoss {
  const gone = new Set(sourceIds.map((s) => s.toLowerCase()));
  let lines = 0;
  let only = 0;
  for (const line of body.split("\n")) {
    const cited = new Set<string>();
    for (const m of line.matchAll(CITE_RE)) m[1].split(/[,;]/).forEach((id) => cited.add(id.trim().toLowerCase()));
    if (![...cited].some((id) => gone.has(id))) continue;
    lines++;
    if ([...cited].every((id) => gone.has(id))) only++;
  }
  return { lines, only };
}
