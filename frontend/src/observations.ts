/** One observation of a source note, as the user corrects it (GET/PUT …/sources/{id}/observations). */
export interface Observation {
  /** A known category key, or a label the AI model made up (kept as written). */
  category: string;
  statement: string;
  evidence: string;
  certainty: Certainty;
  when: string | null;
  sensitive: boolean;
}

export type Certainty = "confirmed" | "likely" | "uncertain";
export const CERTAINTIES: Certainty[] = ["confirmed", "likely", "uncertain"];

const PERSON_CATEGORIES: Record<string, string> = {
  identity: "Identity",
  personality: "Personality",
  communication: "Communication",
  interests: "Interests",
  preferences: "Preferences",
  values: "Values",
  work_education: "Work & education",
  relationships: "Relationships",
  life_events: "Life events",
  appearance: "Appearance",
  health_wellbeing: "Health & wellbeing",
  relationship_with_user: "Our relationship",
  other: "Other",
};

const ORG_CATEGORIES: Record<string, string> = {
  identity: "Identity",
  products_services: "Products & services",
  people_roles: "People & roles",
  culture: "Culture",
  milestones: "Milestones & news",
  contact: "Contact & places",
  relationship_with_user: "Our relationship",
  other: "Other",
};

/** What an observation about a person, or about an organization, can be filed under. */
export const categoriesFor = (org: boolean): Record<string, string> => (org ? ORG_CATEGORIES : PERSON_CATEGORIES);

/** Same labels the backend writes into the notes (observations.CATEGORY_LABELS). */
export const CATEGORY_LABELS: Record<string, string> = { ...PERSON_CATEGORIES, ...ORG_CATEGORIES };

export const categoryLabel = (category: string): string => CATEGORY_LABELS[category] ?? category;

export const blankObservation = (): Observation => ({
  category: "other",
  statement: "",
  evidence: "",
  certainty: "confirmed",
  when: null,
  sensitive: false,
});

/** Whitespace the server folds anyway (it keeps each observation on one line) does not count as an edit. */
const norm = (s: string | null | undefined) => (s ?? "").split(/\s+/).filter(Boolean).join(" ");

export function sameObservation(a: Observation, b: Observation): boolean {
  return (
    a.category === b.category &&
    norm(a.statement) === norm(b.statement) &&
    norm(a.evidence) === norm(b.evidence) &&
    a.certainty === b.certainty &&
    norm(a.when) === norm(b.when) &&
    a.sensitive === b.sensitive
  );
}

/** An observation as one line for the review agent. */
export function describe(o: Observation): string {
  const when = norm(o.when) ? ` (when: ${norm(o.when)})` : "";
  const evidence = norm(o.evidence) ? ` — evidence: ${norm(o.evidence)}` : "";
  return `[${categoryLabel(o.category)} · ${o.certainty}${o.sensitive ? " · sensitive" : ""}] ${norm(o.statement)}${when}${evidence}`;
}

export interface ObservationDiff {
  removed: Observation[];
  changed: { before: Observation; after: Observation }[];
  added: Observation[];
}

/**
 * What the user changed. `draft` keeps, for each observation, the index it had in `before` (`from`), or
 * none for a new one: an edited observation reads as changed, not as one removed and one added.
 */
export function diffObservations(before: Observation[], draft: { from?: number; obs: Observation }[]): ObservationDiff {
  const kept = new Set(draft.map((d) => d.from).filter((i): i is number => i !== undefined));
  return {
    removed: before.filter((_, i) => !kept.has(i)),
    changed: draft
      .filter((d) => d.from !== undefined && !sameObservation(before[d.from], d.obs))
      .map((d) => ({ before: before[d.from!], after: d.obs })),
    added: draft.filter((d) => d.from === undefined).map((d) => d.obs),
  };
}

export const isEmptyDiff = (d: ObservationDiff): boolean => !d.removed.length && !d.changed.length && !d.added.length;

/** The message that asks the review agent to bring the profile in line with the corrected note. */
export function profileUpdateRequest(sourceId: string, diff: ObservationDiff): string {
  const lines = [
    `I corrected the observations of source ${sourceId} by hand. The note is already saved with my corrections — ` +
      `do not edit ${sourceId} again. Update the profile so it matches: fix or remove what came from the wrong or ` +
      `removed observations (unless other sources still support it), add what is new, and cite ${sourceId} ` +
      `as the profile cites its sources. If the profile already matches, change nothing and say so.`,
  ];
  if (diff.removed.length) lines.push("", "Removed (wrong):", ...diff.removed.map((o) => `- ${describe(o)}`));
  if (diff.changed.length)
    lines.push(
      "",
      "Corrected:",
      ...diff.changed.map((c) => `- was: ${describe(c.before)}\n  now: ${describe(c.after)}`),
    );
  if (diff.added.length) lines.push("", "Added:", ...diff.added.map((o) => `- ${describe(o)}`));
  return lines.join("\n");
}
