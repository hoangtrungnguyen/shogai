// Updates of the Mac app: what the sidebar and the dialog say in each phase. Pure functions, tested in
// tests/updates.test.ts.
import { downloadPercent, mb } from "./download.ts";
import type { UpdateInfo } from "./types";

/** "update" is about the newer version, "news" about the one that runs, after an update. */
export type UpdateDialogKind = "update" | "news";

/** Downloading or checking the download now: follow it closely. */
export function inProgress(info: Pick<UpdateInfo, "phase"> | undefined): boolean {
  return info?.phase === "downloading" || info?.phase === "preparing";
}

export function updatePercent(info: UpdateInfo): number {
  return downloadPercent({ done_bytes: info.done_bytes, total_bytes: info.offer?.size ?? 0 });
}

export function progressLabel(info: UpdateInfo): string {
  if (info.phase === "preparing") return "Checking the download…";
  return `${mb(info.done_bytes)} of ${mb(info.offer?.size ?? 0)} · ${updatePercent(info)}%`;
}

/** The sidebar's button: something to do about an update, or what the last one brought. Undefined when neither, and
 *  for a version this Mac can't have (Settings says why). */
export function updateButton(info: UpdateInfo | undefined): { label: string; dialog: UpdateDialogKind } | undefined {
  if (info?.offer && !info.offer.problem) {
    const { version } = info.offer;
    const labels: Record<UpdateInfo["phase"], string> = {
      none: "",
      available: `Update to ${version}`,
      failed: `Update to ${version}`,
      downloading: `Downloading ${version} · ${updatePercent(info)}%`,
      preparing: `Checking ${version}…`,
      ready: info.by_hand ? `Install ${version}` : `Restart to update`,
    };
    return { label: labels[info.phase], dialog: "update" };
  }
  if (info?.updated_from) return { label: `What's new in ${info.version}`, dialog: "news" };
  return undefined;
}

/** The button that starts, or continues, the download, with how much there is to fetch. */
export function downloadLabel(info: UpdateInfo): string {
  const size = info.offer?.size ?? 0;
  const toFetch = info.done_bytes > 0 ? `${mb(size - info.done_bytes)} left` : mb(size);
  if (info.phase === "failed") return `Try again (${toFetch})`;
  return `${info.done_bytes > 0 ? "Continue the download" : "Download the update"} (${toFetch})`;
}

/** Why Shōgai doesn't look for updates, for the menu's Check for Updates…. */
export function updatesOff(offline: boolean | undefined): string {
  return offline
    ? "Offline mode is on, so Shōgai can't look for a new version."
    : "This copy of Shōgai doesn't look for new versions by itself.";
}
