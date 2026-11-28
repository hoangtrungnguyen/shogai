/** People you opened lately (newest first), kept in this browser for the quick search and pickers. */

const KEY = "shogai.recentPeople";
const MAX = 8;

export function recentPeople(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(KEY) || "[]");
    return Array.isArray(saved) ? saved.filter((s): s is string => typeof s === "string").slice(0, MAX) : [];
  } catch {
    return []; // storage blocked or corrupted: nothing recent
  }
}

export function rememberPerson(slug: string): void {
  try {
    localStorage.setItem(KEY, JSON.stringify([slug, ...recentPeople().filter((s) => s !== slug)].slice(0, MAX)));
  } catch {
    /* storage blocked: nothing to remember */
  }
}
