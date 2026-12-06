// The review chat's history for the model (src/review.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { forModel, latestBatch, trimDiff } from "../src/review.ts";
import type { Correction } from "../src/types.ts";

const change = (over: Partial<Correction>): Correction => ({
  id: "c1",
  kind: "profile",
  label: "Edited the profile",
  source_id: null,
  old: "Born in 2008",
  new: "Born in 2007",
  undone: false,
  ...over,
});

describe("forModel", () => {
  it("passes plain messages through", () => {
    assert.equal(forModel({ role: "user", content: "s5 is her" }), "s5 is her");
    assert.equal(forModel({ role: "assistant", content: "Done.", changes: [] }), "Done.");
  });

  it("lists the edits of an answer and marks the undone ones", () => {
    const text = forModel({
      role: "assistant",
      content: "Fixed.",
      changes: [change({}), change({ id: "c2", kind: "remove", label: "Removed source s5", old: "", new: "", undone: true })],
    });
    assert.equal(
      text,
      'Fixed.\n\n[Edits made with tools in this answer]\n- Edited the profile: "Born in 2008" → "Born in 2007"\n' +
        "- Removed source s5 (UNDONE by the user)",
    );
  });
});

describe("trimDiff", () => {
  it("keeps only the changed lines", () => {
    const d = trimDiff("a\nb\nc\nd", "a\nB\nc\nd");
    assert.deepEqual(d, { old: "b", new: "B", before: 1, after: 2 });
  });

  it("shows a pure insertion or deletion with an empty side", () => {
    assert.deepEqual(trimDiff("a\nc", "a\nb\nc"), { old: "", new: "b", before: 1, after: 1 });
    assert.deepEqual(trimDiff("a\nb\nc", "a\nc"), { old: "b", new: "", before: 1, after: 1 });
  });

  it("leaves a one-line edit whole", () => {
    assert.deepEqual(trimDiff("Born in 2008", "Born in 2007"), { old: "Born in 2008", new: "Born in 2007", before: 0, after: 0 });
  });
});

describe("latestBatch", () => {
  it("picks the sources of the newest consume", () => {
    const sources = [
      { id: "s1", created: "2026-12-01T10:00:00+00:00" },
      { id: "s3", created: "2026-12-06T09:31:16+00:00" },
      { id: "s2", created: "2026-12-06T09:31:15+00:00" },
      { id: "s10", created: "2026-12-06T09:31:15+00:00" },
    ];
    assert.deepEqual(latestBatch(sources), ["s2", "s10", "s3"]);
  });

  it("is empty without sources", () => {
    assert.deepEqual(latestBatch([]), []);
  });
});
