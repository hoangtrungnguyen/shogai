// The local model's download: progress text, and when the Mac app shows its setup screen (TSK-009.5).
// Pure functions, tested in tests/download.test.ts.
import type { DownloadState, DownloadStatus } from "./types";

export const mb = (bytes: number) => `${Math.round(bytes / 1e6).toLocaleString("en-US")} MB`;

/** Whole percent done, 100 only once every byte is there. */
export function downloadPercent(d: Pick<DownloadStatus, "done_bytes" | "total_bytes">): number {
  if (d.total_bytes <= 0) return 0;
  const percent = Math.floor((100 * d.done_bytes) / d.total_bytes);
  return d.done_bytes >= d.total_bytes ? 100 : Math.min(percent, 99);
}

export function downloadLabel(d: DownloadStatus): string {
  const of = `${mb(d.done_bytes)} of ${mb(d.total_bytes)}`;
  switch (d.state) {
    case "ready":
      return `Downloaded (${mb(d.total_bytes)})`;
    case "downloading":
      return `${of} · ${downloadPercent(d)}%`;
    case "paused":
      return `Paused at ${of}`;
    case "failed":
      return d.done_bytes > 0 ? `Stopped at ${of}` : "Not downloaded";
    case "missing":
      return `Not downloaded yet (${mb(d.total_bytes)})`;
    case "unavailable":
      return d.error ?? "Can't be downloaded here";
  }
}

/** The button that starts the download in this state, if any. */
export function downloadAction(state: DownloadState): string | undefined {
  if (state === "missing") return "Download";
  if (state === "paused") return "Resume";
  if (state === "failed") return "Retry";
  return undefined;
}

/** What the user chose on the setup screen: keep downloading out of sight, or go without the local model. */
export type SetupChoice = "background" | "skipped";
export const SETUP_KEY = "shogai.modelSetup";

export function readSetupChoice(storage: Pick<Storage, "getItem"> | undefined): SetupChoice | undefined {
  const value = storage?.getItem(SETUP_KEY);
  return value === "background" || value === "skipped" ? value : undefined;
}

/** Show the setup screen, and start (or resume) the download? Only in the Mac app, while the model is missing.
 *  After "background" the download resumes at launch without the screen; after "skipped" nothing happens. */
export function setupPlan(
  desktop: boolean | undefined,
  state: DownloadState | undefined,
  choice: SetupChoice | undefined,
): { show: boolean; start: boolean } {
  if (!desktop || !state || state === "ready" || state === "unavailable" || choice === "skipped")
    return { show: false, start: false };
  return { show: choice === undefined, start: state === "missing" || state === "paused" };
}
