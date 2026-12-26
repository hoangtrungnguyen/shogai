// What the sidebar and the dialog say about the Mac app's updates (src/updates.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { UpdateInfo } from "../src/types.ts";
import { downloadLabel, inProgress, progressLabel, updateButton, updatesOff } from "../src/updates.ts";

const offer = { version: "0.4.0", published: "2026-12-24T08:00:00Z", notes: "", page: "", size: 62_000_000, problem: null };

function info(change: Partial<UpdateInfo>): UpdateInfo {
  return {
    version: "0.3.3", auto: true, checked_at: null, phase: "available", offer, done_bytes: 0, error: null,
    by_hand: null, updated_from: null, notes: null, page: null, ...change,
  };
}

describe("updateButton", () => {
  it("shows nothing when there is nothing to do", () => {
    assert.equal(updateButton(undefined), undefined);
    assert.equal(updateButton(info({ phase: "none", offer: null })), undefined);
  });

  it("follows an update from the offer to the restart", () => {
    const label = (change: Partial<UpdateInfo>) => updateButton(info(change))?.label;
    assert.equal(label({}), "Update to 0.4.0");
    assert.equal(label({ phase: "downloading", done_bytes: 31_000_000 }), "Downloading 0.4.0 · 50%");
    assert.equal(label({ phase: "preparing", done_bytes: 62_000_000 }), "Checking 0.4.0…");
    assert.equal(label({ phase: "failed" }), "Update to 0.4.0");
    assert.equal(label({ phase: "ready" }), "Restart to update");
    assert.equal(label({ phase: "ready", by_hand: "It is on another disk." }), "Install 0.4.0");
  });

  it("does not push a version this Mac can't have", () => {
    assert.equal(updateButton(info({ offer: { ...offer, problem: "It needs macOS 16." } })), undefined);
  });

  it("tells about the last update, unless a newer one waits", () => {
    const updated = { version: "0.4.0", updated_from: "0.3.3" };
    assert.deepEqual(updateButton(info({ ...updated, phase: "none", offer: null })), {
      label: "What's new in 0.4.0",
      dialog: "news",
    });
    const newer = { ...offer, version: "0.5.0" };
    assert.equal(updateButton(info({ ...updated, offer: newer }))?.label, "Update to 0.5.0");
  });
});

describe("the download", () => {
  it("is followed while it runs", () => {
    assert.ok(inProgress(info({ phase: "downloading" })) && inProgress(info({ phase: "preparing" })));
    assert.ok(!inProgress(info({ phase: "ready" })) && !inProgress(undefined));
  });

  it("says how far it is", () => {
    assert.equal(progressLabel(info({ phase: "downloading", done_bytes: 15_500_000 })), "16 MB of 62 MB · 25%");
    assert.equal(progressLabel(info({ phase: "preparing", done_bytes: 62_000_000 })), "Checking the download…");
  });

  it("starts, continues or is tried again", () => {
    assert.equal(downloadLabel(info({})), "Download the update (62 MB)");
    assert.equal(downloadLabel(info({ done_bytes: 12_000_000 })), "Continue the download (50 MB left)");
    assert.equal(downloadLabel(info({ phase: "failed", done_bytes: 12_000_000 })), "Try again (50 MB left)");
    assert.equal(downloadLabel(info({ phase: "failed" })), "Try again (62 MB)"); // a damaged download is deleted
  });
});

describe("updatesOff", () => {
  it("says why nothing is looked for", () => {
    assert.match(updatesOff(true), /Offline mode/);
    assert.match(updatesOff(false), /This copy/);
  });
});
