// Feedback (TSK-009.10): pure helpers, tested in tests/feedback.test.ts.
import type { FeedbackInfo, Health } from "./types";

/** Pages counted by name; any other path is "other". The server keeps the same list (feedback_vocab.json). */
const PAGES = ["circle", "consume", "advisor", "resources", "me", "requests", "usage", "models", "settings"];

/**
 * The route template of a path: what the weekly usage counts name a page by. Never the path itself, which can name
 * a person (/people/<slug>): "/people/minh-anh" is "person", "/people/minh-anh/review" is "review". An organization's
 * page (/orgs/<slug>) is "org", and its review is "review" too; a resource's (/resources/<slug>) is "resource".
 * Sorting a folder (/consume/folder) is part of "consume".
 */
export function routeTemplate(pathname: string): string {
  const parts = pathname.split("/").filter(Boolean);
  if (parts.length === 0) return "people";
  if (parts[0] === "people" || parts[0] === "orgs") {
    if (parts.length === 2) return parts[0] === "orgs" ? "org" : "person";
    if (parts.length === 3 && parts[2] === "review") return "review";
    return "other";
  }
  if (parts[0] === "resources" && parts.length === 2) return "resource";
  if (parts.join("/") === "consume/folder") return "consume";
  return parts.length === 1 && PAGES.includes(parts[0]) ? parts[0] : "other";
}

/** Ask for consent now? Only when the server has feedback on, the user has not decided, and nothing else (the Mac
 *  app's model setup) is on screen. */
export function askConsent(
  health: Pick<Health, "feedback"> | undefined,
  info: Pick<FeedbackInfo, "consent"> | undefined,
  blocked: boolean,
): boolean {
  return !!health?.feedback && !!info && info.consent === null && !blocked;
}

/** How long the app runs before it checks whether to show the quick form. */
export const PROMPT_AFTER_MS = 2 * 60 * 1000;

export const MAX_TEXT = 1000;
