// The local model's download text and the Mac app's setup screen (src/download.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { downloadAction, downloadLabel, downloadPercent, readSetupChoice, setupPlan } from "../src/download.ts";
import type { DownloadStatus } from "../src/types.ts";

const status = (state: DownloadStatus["state"], done: number, error: string | null = null): DownloadStatus => ({
  state,
  done_bytes: done,
  total_bytes: 737504352,
  files: ["Qwen3.5-0.8B-Q4_K_M.gguf", "Qwen3.5-0.8B-mmproj-F16.gguf"],
  folder: "/models",
  error,
});

describe("download progress", () => {
  it("counts whole percents and reaches 100 only when done", () => {
    assert.equal(downloadPercent({ done_bytes: 0, total_bytes: 0 }), 0);
    assert.equal(downloadPercent({ done_bytes: 312e6, total_bytes: 737504352 }), 42);
    assert.equal(downloadPercent({ done_bytes: 737504351, total_bytes: 737504352 }), 99);
    assert.equal(downloadPercent({ done_bytes: 737504352, total_bytes: 737504352 }), 100);
  });

  it("says where the download is", () => {
    assert.equal(downloadLabel(status("downloading", 312e6)), "312 MB of 738 MB · 42%");
    assert.equal(downloadLabel(status("paused", 312e6)), "Paused at 312 MB of 738 MB");
    assert.equal(downloadLabel(status("missing", 0)), "Not downloaded yet (738 MB)");
    assert.equal(downloadLabel(status("ready", 737504352)), "Downloaded (738 MB)");
    assert.equal(downloadLabel(status("failed", 0, "No connection")), "Not downloaded");
    assert.equal(downloadLabel(status("unavailable", 0, "local-llm.sh is missing.")), "local-llm.sh is missing.");
  });

  it("offers the button that fits", () => {
    assert.equal(downloadAction("missing"), "Download");
    assert.equal(downloadAction("paused"), "Resume");
    assert.equal(downloadAction("failed"), "Retry");
    assert.equal(downloadAction("downloading"), undefined);
    assert.equal(downloadAction("ready"), undefined);
  });
});

describe("setup screen", () => {
  it("shows in the Mac app while the model is missing, and starts the download", () => {
    assert.deepEqual(setupPlan(true, "missing", undefined), { show: true, start: true });
    assert.deepEqual(setupPlan(true, "paused", undefined), { show: true, start: true });
    assert.deepEqual(setupPlan(true, "downloading", undefined), { show: true, start: false });
    assert.deepEqual(setupPlan(true, "failed", undefined), { show: true, start: false }); // the user retries
  });

  it("never shows from source, once ready, or when it can't download", () => {
    for (const [desktop, state] of [
      [false, "missing"],
      [undefined, "missing"],
      [true, "ready"],
      [true, "unavailable"],
      [true, undefined],
    ] as const)
      assert.deepEqual(setupPlan(desktop, state, undefined), { show: false, start: false });
  });

  it("keeps downloading out of sight after 'background', and leaves it after 'skipped'", () => {
    assert.deepEqual(setupPlan(true, "paused", "background"), { show: false, start: true });
    assert.deepEqual(setupPlan(true, "downloading", "background"), { show: false, start: false });
    assert.deepEqual(setupPlan(true, "missing", "skipped"), { show: false, start: false });
  });

  it("reads only the choices it knows", () => {
    const storage = (value: string | null) => ({ getItem: () => value });
    assert.equal(readSetupChoice(storage("background")), "background");
    assert.equal(readSetupChoice(storage("skipped")), "skipped");
    assert.equal(readSetupChoice(storage("later")), undefined);
    assert.equal(readSetupChoice(undefined), undefined);
  });
});
