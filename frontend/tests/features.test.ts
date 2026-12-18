// Parts of the app the server can turn off (src/features.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { publicProfile } from "../src/features.ts";

describe("public profile flag", () => {
  it("is unknown until the server answers", () => {
    assert.equal(publicProfile(undefined), undefined);
  });

  it("follows the server, and is on for a server from before the flag", () => {
    assert.equal(publicProfile({ public_profile: true }), true);
    assert.equal(publicProfile({ public_profile: false }), false);
    assert.equal(publicProfile({}), true);
  });
});
