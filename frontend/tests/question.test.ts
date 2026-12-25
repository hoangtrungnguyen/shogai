import assert from "node:assert/strict";
import { test } from "node:test";
import { cleanQuestion, questionLength } from "../src/ask/question.ts";

test("a question is counted the way the server counts it", () => {
  assert.equal(questionLength("  \n "), 0);
  assert.equal(questionLength(" Trà gì? \n"), 7);
  assert.equal(questionLength("👍🏽"), 2); // two code points, as in Python
  assert.equal(questionLength("ế".normalize("NFD")), 1);
});

test("what is sent is what was counted", () => {
  assert.equal(cleanQuestion(" a\r\nb\rc "), "a\nb\nc");
  assert.equal(cleanQuestion("ế".normalize("NFD")), "ế");
});
