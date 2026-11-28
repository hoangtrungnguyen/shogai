/**
 * Find people in your circle by name: instant, in the browser, forgiving of accents.
 *
 * - Accents and case don't matter: "truong", "TRUONG" and "Trương" all find Trương Bảo Ngọc.
 * - Each word you type matches the start of a word in the name, in any order: "ngoc", "bao ngoc",
 *   "ngoc truong". A word never matches from its middle, so "uyen" finds Uyên but not every Nguyễn.
 * - Words typed together ("baongoc") and initials ("tbn") work too.
 * - Aliases (nicknames) count as names. Relationship and tags, and optionally the summary, are searched
 *   as well, ranked below any name match.
 *
 * Better matches come first: the whole name, then names that start with what you typed, then names
 * with every word you typed. Ties go to the higher priority (1 first), then the name.
 *
 * Keep this module free of runtime imports: its tests run it in Node (`npm test`).
 */
import type { PersonSummary } from "./types";

/* ----------------------------------------------------------------- folding */

/** Letters that don't lose their accent by Unicode decomposition. */
const SPECIAL: Record<string, string> = {
  đ: "d",
  ð: "d",
  ł: "l",
  ø: "o",
  ß: "ss",
  æ: "ae",
  œ: "oe",
  ı: "i",
  þ: "th",
};
const MARKS = /\p{M}/gu;
const WORD = /[\p{L}\p{N}]+/gu;
const foldCache = new Map<string, string>();

function foldChar(ch: string): string {
  let out = foldCache.get(ch);
  if (out === undefined) {
    const lower = ch.toLowerCase();
    out = SPECIAL[lower] ?? lower.normalize("NFD").replace(MARKS, "");
    foldCache.set(ch, out);
  }
  return out;
}

/** Lowercase without accents: "Nguyễn Văn Đạt" → "nguyen van dat". */
export function fold(text: string): string {
  let out = "";
  for (const ch of text.normalize("NFC")) out += foldChar(ch);
  return out;
}

/** The words of a text, folded: "Trương Bảo-Ngọc" → ["truong", "bao", "ngoc"]. */
export function foldWords(text: string): string[] {
  return fold(text).match(WORD) ?? [];
}

/* ------------------------------------------------------------------- index */

interface Word {
  /** Offsets in the folded text. */
  start: number;
  text: string;
}

/** A name or alias, ready to match and to highlight. */
interface Term {
  /** As written (NFC). Ranges index its code points. */
  text: string;
  words: Word[];
  /** Folded-text offset → code point index in `text`. */
  map: number[];
}

interface Entry {
  person: PersonSummary;
  name: Term;
  aliases: Term[];
  /** Folded words of the relationship and tags. */
  meta: string[];
  /** Folded words of the summary. */
  summary: string[];
}

export interface PeopleIndex {
  entries: Entry[];
}

function makeTerm(raw: string): Term {
  const text = raw.normalize("NFC");
  const chars = Array.from(text);
  let folded = "";
  const map: number[] = [];
  for (let i = 0; i < chars.length; i++) {
    const f = foldChar(chars[i]);
    folded += f;
    for (let k = 0; k < f.length; k++) map.push(i);
  }
  const words = Array.from(folded.matchAll(WORD), (m) => ({ start: m.index ?? 0, text: m[0] }));
  return { text, words, map };
}

/** Prepare people for searching. Rebuild it when the list changes (it is cheap). */
export function buildIndex(people: PersonSummary[]): PeopleIndex {
  return {
    entries: people.map((person) => ({
      person,
      name: makeTerm(person.name),
      aliases: person.aliases.filter((a) => a.trim()).map(makeTerm),
      meta: foldWords([person.relationship, ...person.tags].join(" ")),
      summary: foldWords(person.summary),
    })),
  };
}

/* ------------------------------------------------------------------ search */

export type Range = [start: number, end: number];

export interface PersonHit {
  person: PersonSummary;
  /** Higher is better; 100 is the whole name. */
  score: number;
  /** What matched: the name, an alias, or other fields (relationship, tags, summary). */
  field: "name" | "alias" | "other";
  /** The alias that matched, when `field` is "alias". */
  alias?: string;
  /** Matched parts of the alias (field "alias") or else the name: code point offsets of its NFC form. */
  ranges: Range[];
}

export interface SearchOptions {
  /** Also match the relationship and tags (default true). */
  meta?: boolean;
  /** Also match the summary (default false). */
  summary?: boolean;
  /** Leave out people this returns false for (before `limit` applies). */
  filter?: (person: PersonSummary) => boolean;
  /** At most this many hits. */
  limit?: number;
  /** Order of equally good hits (default: priority, 1 first, then name). */
  tieBreak?: (a: PersonSummary, b: PersonSummary) => number;
}

/** The score of the whole name (or alias). */
export const EXACT = 100;
/** An alias scores this much below the same match on the name. */
const ALIAS_PENALTY = 2;
/** Every query word found in the person's names, relationship or tags, but not all in one name. */
const META_SCORE = 8;
/** ...and some only in the summary. */
const SUMMARY_SCORE = 4;
/** Shorter query words aren't looked for in the summary. */
const MIN_SUMMARY_WORD = 3;

export const byPriority = (a: PersonSummary, b: PersonSummary) =>
  a.properties.priority - b.properties.priority || a.name.localeCompare(b.name);

interface TermMatch {
  score: number;
  /** [start, end) offsets in the term's folded text. */
  spans: Range[];
}

const prefixSpan = (word: Word, length: number): Range => [word.start, word.start + length];

/**
 * Score of a match where query word k matched term word `at[k]`: words in order and from the
 * first word beat words in order, which beat words in any order; whole words beat word starts.
 */
function wordScore(words: Word[], query: string[], at: number[]): number {
  const complete = query.filter((q, k) => words[at[k]].text.length === q.length).length;
  const inOrder = at.every((w, k) => k === 0 || w > at[k - 1]);
  const fromStart = at.every((w, k) => w === k);
  if (fromStart && complete === query.length && query.length === words.length) return EXACT;
  const base = fromStart ? 30 : inOrder ? 20 : 10;
  return base + Math.round((40 * complete) / query.length);
}

/** Assign each query word to a distinct term word it starts, keeping the order if possible. */
function assign(words: Word[], query: string[]): number[] | null {
  // In order: each query word takes the first matching word after the previous one.
  const inOrder: number[] = [];
  for (const q of query) {
    const from = inOrder.length ? inOrder[inOrder.length - 1] + 1 : 0;
    const i = words.findIndex((w, j) => j >= from && w.text.startsWith(q));
    if (i < 0) break;
    inOrder.push(i);
  }
  if (inOrder.length === query.length) return inOrder;
  // Any order: longest query words first, each to the first free word it starts.
  const at: number[] = new Array(query.length);
  const taken = new Set<number>();
  const longestFirst = query.map((q, k) => [q, k] as const).sort((a, b) => b[0].length - a[0].length);
  for (const [q, k] of longestFirst) {
    const i = words.findIndex((w, j) => !taken.has(j) && w.text.startsWith(q));
    if (i < 0) return null;
    taken.add(i);
    at[k] = i;
  }
  return at;
}

function matchTerm(term: Term, query: string[]): TermMatch | null {
  const { words } = term;
  if (!words.length) return null;
  if (query.length === 1) {
    // One word: the best of every word it starts (a whole later word beats the start of the first).
    const [q] = query;
    let best: TermMatch | null = null;
    for (let i = 0; i < words.length; i++) {
      if (!words[i].text.startsWith(q)) continue;
      const score = wordScore(words, query, [i]);
      if (!best || score > best.score) best = { score, spans: [prefixSpan(words[i], q.length)] };
    }
    return best ?? joined(words, q) ?? initials(words, q);
  }
  const at = assign(words, query);
  if (!at) return null;
  return { score: wordScore(words, query, at), spans: at.map((w, k) => prefixSpan(words[w], query[k].length)) };
}

/** Words typed without spaces, from the start of a word: "baongoc" in Trương Bảo Ngọc. */
function joined(words: Word[], q: string): TermMatch | null {
  for (let i = 0; i < words.length; i++) {
    const spans: Range[] = [];
    let rest = q;
    for (let j = i; j < words.length && rest; j++) {
      const w = words[j].text;
      const take = Math.min(w.length, rest.length);
      if (w.slice(0, take) !== rest.slice(0, take)) break;
      // Every word but the last must be typed whole.
      if (take < rest.length && take < w.length) break;
      spans.push(prefixSpan(words[j], take));
      rest = rest.slice(take);
    }
    if (!rest && spans.length > 1) return { score: 25, spans };
  }
  return null;
}

/** The first letter of every word: "tbn" for Trương Bảo Ngọc. */
function initials(words: Word[], q: string): TermMatch | null {
  if (words.length < 2 || q.length !== words.length) return null;
  if (!words.every((w, i) => w.text[0] === q[i])) return null;
  return { score: 22, spans: words.map((w) => prefixSpan(w, 1)) };
}

/** Folded spans → code point ranges of the term's text, sorted and merged. */
function toRanges(term: Term, spans: Range[]): Range[] {
  const ranges = spans
    .filter(([s, e]) => e > s)
    .map(([s, e]): Range => [term.map[s], term.map[e - 1] + 1])
    .sort((a, b) => a[0] - b[0]);
  const merged: Range[] = [];
  for (const r of ranges) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  }
  return merged;
}

function matchEntry(entry: Entry, query: string[], options: SearchOptions): Omit<PersonHit, "person"> | null {
  let best: Omit<PersonHit, "person"> | null = null;
  const name = matchTerm(entry.name, query);
  if (name) best = { score: name.score, field: "name", ranges: toRanges(entry.name, name.spans) };
  for (const alias of entry.aliases) {
    const m = matchTerm(alias, query);
    if (m && (!best || m.score - ALIAS_PENALTY > best.score))
      best = { score: m.score - ALIAS_PENALTY, field: "alias", alias: alias.text, ranges: toRanges(alias, m.spans) };
  }
  if (best) return best;

  // Every word somewhere: in the names, the relationship or tags, or the summary.
  const nameWords = [entry.name, ...entry.aliases].flatMap((t) => t.words.map((w) => w.text));
  let inSummary = false;
  for (const q of query) {
    const starts = (w: string) => w.startsWith(q);
    if (nameWords.some(starts) || (options.meta !== false && entry.meta.some(starts))) continue;
    // In running text, one or two letters start too many words ("an": and, another…).
    if (options.summary && q.length >= MIN_SUMMARY_WORD && entry.summary.some(starts)) inSummary = true;
    else return null;
  }
  const spans = entry.name.words.filter((w) => query.some((q) => w.text.startsWith(q))).map((w) => {
    const q = query.filter((x) => w.text.startsWith(x)).sort((a, b) => b.length - a.length)[0];
    return prefixSpan(w, q.length);
  });
  return { score: inSummary ? SUMMARY_SCORE : META_SCORE, field: "other", ranges: toRanges(entry.name, spans) };
}

/** People matching the query, best first. An empty query matches no one. */
export function searchPeople(index: PeopleIndex, query: string, options: SearchOptions = {}): PersonHit[] {
  const words = foldWords(query);
  if (!words.length) return [];
  const tieBreak = options.tieBreak ?? byPriority;
  const hits: PersonHit[] = [];
  for (const entry of index.entries) {
    if (options.filter && !options.filter(entry.person)) continue;
    const hit = matchEntry(entry, words, options);
    if (hit) hits.push({ person: entry.person, ...hit });
  }
  hits.sort((a, b) => b.score - a.score || tieBreak(a.person, b.person));
  return options.limit === undefined ? hits : hits.slice(0, options.limit);
}

/** Split a name into plain and matched parts, for highlighting the ranges of a hit. */
export function highlightParts(text: string, ranges: Range[]): { text: string; hit: boolean }[] {
  const chars = Array.from(text.normalize("NFC"));
  const parts: { text: string; hit: boolean }[] = [];
  let at = 0;
  for (const [start, end] of ranges) {
    const s = Math.max(start, at);
    const e = Math.min(end, chars.length);
    if (e <= s) continue;
    if (s > at) parts.push({ text: chars.slice(at, s).join(""), hit: false });
    parts.push({ text: chars.slice(s, e).join(""), hit: true });
    at = e;
  }
  if (at < chars.length) parts.push({ text: chars.slice(at).join(""), hit: false });
  return parts;
}
