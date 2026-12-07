// What deleting a source takes from the profile (src/citations.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { citationLoss } from "../src/citations.ts";

const body = [
  "# Bảo Châu",
  "- Wears glasses [s2]",
  "- Dark hair [s2, s6]",
  "- Studies in Hanoi [s4] and loves tea [S2]",
  "- Book club [s12]",
  "- Plain line, no citation",
].join("\n");

describe("citationLoss", () => {
  it("counts the lines citing a source, and those left with no other source", () => {
    assert.deepEqual(citationLoss(body, ["s2"]), { lines: 3, only: 1 });
    assert.deepEqual(citationLoss(body, ["s2", "s6"]), { lines: 3, only: 2 });
  });

  it("does not take s1 for s12", () => {
    assert.deepEqual(citationLoss(body, ["s1"]), { lines: 0, only: 0 });
  });
});
