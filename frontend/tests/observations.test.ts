// Correcting a source's observations (src/observations.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  blankObservation,
  categoryLabel,
  diffObservations,
  isEmptyDiff,
  type Observation,
  profileUpdateRequest,
  sameObservation,
} from "../src/observations.ts";

const obs = (statement: string, extra: Partial<Observation> = {}): Observation => ({
  ...blankObservation(),
  statement,
  evidence: "photo",
  ...extra,
});

describe("observations", () => {
  it("labels known categories and keeps made-up ones", () => {
    assert.equal(categoryLabel("relationship_with_user"), "Our relationship");
    assert.equal(categoryLabel("Lifestyle"), "Lifestyle");
  });

  it("ignores whitespace the server folds", () => {
    assert.ok(sameObservation(obs("Wears  glasses.\n"), obs("Wears glasses.")));
    assert.ok(sameObservation(obs("x", { when: "" }), obs("x", { when: null })));
    assert.ok(!sameObservation(obs("x"), obs("x", { certainty: "likely" })));
  });

  it("tells changed, removed and added observations apart", () => {
    const before = [obs("Wears glasses."), obs("Met at a wedding."), obs("Likes tea.")];
    const unchanged = before.map((o, i) => ({ from: i, obs: o }));
    assert.ok(isEmptyDiff(diffObservations(before, unchanged)));

    const diff = diffObservations(before, [
      { from: 0, obs: obs("Wears contact lenses.") },
      { from: 2, obs: before[2] },
      { obs: obs("Reads novels.", { category: "interests" }) },
    ]);
    assert.deepEqual(diff.removed.map((o) => o.statement), ["Met at a wedding."]);
    assert.deepEqual(diff.changed.map((c) => [c.before.statement, c.after.statement]), [
      ["Wears glasses.", "Wears contact lenses."],
    ]);
    assert.deepEqual(diff.added.map((o) => o.statement), ["Reads novels."]);

    const message = profileUpdateRequest("s6", diff);
    assert.match(message, /do not edit s6 again/);
    assert.match(message, /Removed \(wrong\):\n- \[Other · confirmed\] Met at a wedding\. — evidence: photo/);
    assert.match(message, /- was: .*Wears glasses\.[^\n]*\n {2}now: .*Wears contact lenses\./);
    assert.match(message, /Added:\n- \[Interests · confirmed\] Reads novels\./);
  });
});
