/**
 * Follow-ups: dates for the dialog, how a follow-up reads, and its Google Calendar link.
 *
 * Nothing is sent to Google from here: the link opens Google Calendar's "new event" page with the event
 * filled in, and the user saves it there. Dates are the browser's local dates (YYYY-MM-DD) and times are
 * local wall-clock times (HH:MM); the link carries the browser's time zone.
 */
import type { FollowUpKind } from "./types";

/** What it takes to describe a follow-up or put it in a calendar: a saved one or the dialog's draft. */
export interface FollowUpFields {
  kind: FollowUpKind;
  title: string;
  date: string | null;
  start: string | null;
  end: string | null;
  note: string;
}

export const KIND_LABEL: Record<FollowUpKind, string> = { "check-in": "Check-in", promise: "Promise" };

/** Minutes a calendar event lasts when the follow-up has a start time but no end. */
export const DEFAULT_MINUTES: Record<FollowUpKind, number> = { "check-in": 30, promise: 15 };

const DAY_MS = 86_400_000;
const pad = (n: number) => String(n).padStart(2, "0");

/** A local date as YYYY-MM-DD (toISOString would give the UTC date, a day off near midnight). */
export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function todayIso(): string {
  return isoDate(new Date());
}

function localDate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function addDays(iso: string, days: number): string {
  const d = localDate(iso);
  d.setDate(d.getDate() + days);
  return isoDate(d);
}

/** The same day n months later, or that month's last day (31 Jan + 1 month = 28 or 29 Feb). */
export function addMonths(iso: string, months: number): string {
  const d = localDate(iso);
  const day = d.getDate();
  d.setDate(1);
  d.setMonth(d.getMonth() + months);
  d.setDate(Math.min(day, new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate()));
  return isoDate(d);
}

/** Whole days from `from` to `to` (both YYYY-MM-DD); negative when `to` is earlier. */
export function daysBetween(from: string, to: string): number {
  const utc = (iso: string) => {
    const [y, m, d] = iso.split("-").map(Number);
    return Date.UTC(y, m - 1, d);
  };
  return Math.round((utc(to) - utc(from)) / DAY_MS);
}

/** The dialog's one-click dates. */
export function quickDates(today: string): { label: string; date: string }[] {
  return [
    { label: "Tomorrow", date: addDays(today, 1) },
    { label: "In 3 days", date: addDays(today, 3) },
    { label: "Next week", date: addDays(today, 7) },
    { label: "In 2 weeks", date: addDays(today, 14) },
    { label: "Next month", date: addMonths(today, 1) },
  ];
}

/** "10:00" + 90 minutes → "11:30"; null when that runs past midnight (an end must be on the same day). */
export function endTime(start: string, minutes: number): string | null {
  const [h, m] = start.split(":").map(Number);
  const total = h * 60 + m + minutes;
  return total < 24 * 60 ? `${pad(Math.floor(total / 60))}:${pad(total % 60)}` : null;
}

/** When a follow-up is due, in words: "Fri 5 Dec" and "in 4 days", "today", "2 days overdue"… */
export interface Due {
  /** The date ("Fri 5 Dec"; the year too when it isn't this year), or "No date". */
  date: string;
  /** "10:00", "10:00–10:30", or "" for all day. */
  time: string;
  /** Relative to today: "today", "tomorrow", "in 3 days", "in 2 weeks", "yesterday", "3 days ago"… */
  relative: string;
  /** Short enough for a badge: "Today", "Tomorrow", "Overdue", or the date. */
  short: string;
  overdue: boolean;
  /** Whole days from today; null without a date. */
  days: number | null;
}

export function describeDue(
  f: Pick<FollowUpFields, "date" | "start" | "end"> & { done?: boolean },
  today: string,
  locale?: string,
): Due {
  const time = f.start ? (f.end ? `${f.start}–${f.end}` : f.start) : "";
  if (!f.date) return { date: "No date", time, relative: "", short: "No date", overdue: false, days: null };
  const days = daysBetween(today, f.date);
  const sameYear = f.date.slice(0, 4) === today.slice(0, 4);
  const date = new Intl.DateTimeFormat(locale, {
    weekday: "short",
    day: "numeric",
    month: "short",
    ...(sameYear ? {} : { year: "numeric" }),
  }).format(localDate(f.date));
  const plural = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;
  let relative: string;
  if (days === 0) relative = "today";
  else if (days === 1) relative = "tomorrow";
  else if (days === -1) relative = "yesterday";
  else if (days > 1) relative = days < 14 ? `in ${days} days` : days < 60 ? `in ${plural(Math.round(days / 7), "week")}` : `in ${plural(Math.round(days / 30), "month")}`;
  else relative = `${plural(-days, "day")} ago`;
  const overdue = !f.done && days < 0;
  if (overdue) relative = `${plural(-days, "day")} overdue`;
  const short = overdue ? "Overdue" : days === 0 ? "Today" : days === 1 ? "Tomorrow" : date;
  return { date, time, relative, short, overdue, days };
}

/* --------------------------------------------------------------- calendar */

/** Lowercase words without accents, so "Ngoc" and "Ngọc" match. */
function words(text: string): string[] {
  return (
    text
      .normalize("NFD")
      .replace(/\p{M}/gu, "")
      .toLowerCase()
      .replace(/đ/g, "d")
      .match(/[\p{L}\p{N}]+/gu) ?? []
  );
}

/**
 * Whether the title already names the person: their full name, a nickname, or the first or last word of
 * their name ("Linh" in Linh Tran, "Lan" in Nguyễn Thị Lan). Middle names don't count: "Thị" or "Văn"
 * alone are ordinary words.
 */
export function namesPerson(title: string, name: string, aliases: string[] = []): boolean {
  const text = ` ${words(title).join(" ")} `;
  const parts = words(name);
  const phrases = [parts, ...aliases.map(words), parts.slice(0, 1), parts.slice(-1)];
  return phrases.some((p) => p.join("").length > 1 && text.includes(` ${p.join(" ")} `));
}

/** The calendar event's title: "Coffee with Linh", "Coffee · Linh Tran", "Promise to Linh Tran: Send the book". */
export function eventTitle(f: Pick<FollowUpFields, "kind" | "title">, name: string, aliases: string[] = []): string {
  const title = f.title.trim();
  const named = namesPerson(title, name, aliases);
  if (f.kind === "promise") return named ? `Promise: ${title}` : `Promise to ${name}: ${title}`;
  return named ? title : `${title} · ${name}`;
}

const stamp = (d: Date) =>
  `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}T${pad(d.getHours())}${pad(d.getMinutes())}00`;

/** Google's `dates`: YYYYMMDD/YYYYMMDD (all day; the end is the next day) or local YYYYMMDDTHHMMSS/…. */
export function eventDates(f: Pick<FollowUpFields, "kind" | "date" | "start" | "end">): string {
  const date = f.date!;
  if (!f.start) return `${date.replaceAll("-", "")}/${addDays(date, 1).replaceAll("-", "")}`;
  const [h, m] = f.start.split(":").map(Number);
  const start = localDate(date);
  start.setHours(h, m);
  let end: Date;
  if (f.end && f.end > f.start) {
    const [eh, em] = f.end.split(":").map(Number);
    end = localDate(date);
    end.setHours(eh, em);
  } else {
    end = new Date(start.getTime() + DEFAULT_MINUTES[f.kind] * 60_000);
  }
  return `${stamp(start)}/${stamp(end)}`;
}

export interface CalendarPerson {
  name: string;
  aliases?: string[];
  /** Their profile in Shōgai, linked from the event's description. */
  profileUrl?: string;
  /** An email to invite (check-ins only); Google asks before it sends the invitation. */
  guest?: string | null;
}

/** The event's description: the note, then a link back to the profile. */
export function eventDetails(f: Pick<FollowUpFields, "kind" | "note">, person: CalendarPerson): string {
  const lines: string[] = [];
  if (f.note.trim()) lines.push(f.note.trim());
  if (person.profileUrl) {
    if (lines.length) lines.push("");
    lines.push(`${person.name} in Shōgai: ${person.profileUrl}`);
  }
  return lines.join("\n");
}

/** Google Calendar's "new event" page with this follow-up filled in (needs a date). */
export function googleCalendarUrl(f: FollowUpFields, person: CalendarPerson, timeZone?: string): string {
  const params: [string, string][] = [
    ["action", "TEMPLATE"],
    ["text", eventTitle(f, person.name, person.aliases)],
    ["dates", eventDates(f)],
  ];
  if (f.start && timeZone) params.push(["ctz", timeZone]);
  const details = eventDetails(f, person);
  if (details) params.push(["details", details]);
  if (f.kind === "check-in" && person.guest) params.push(["add", person.guest]);
  return `https://calendar.google.com/calendar/render?${params.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&")}`;
}

/** The browser's time zone (IANA name, e.g. "Asia/Ho_Chi_Minh"), if it says. */
export function browserTimeZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}
