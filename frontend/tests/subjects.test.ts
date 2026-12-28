// People and organizations by their ref (src/subjects.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { buildIndex, searchPeople } from "../src/search.ts";
import { asPerson, isOrg, orgRef, shortName, subjectPath } from "../src/subjects.ts";
import type { OrgSummary, PersonSummary } from "../src/types.ts";

// Invented organizations and people only.
const org = (slug: string, name: string, aliases: string[] = []): OrgSummary => ({
  slug,
  ref: `orgs/${slug}`,
  name,
  relationship: "a client",
  aliases,
  tags: [],
  summary: "",
  avatar: null,
  created: "",
  updated: "",
  source_count: 0,
  properties: {
    website: "https://harbor.example",
    phone: null,
    email: null,
    address: null,
    linkedin: null,
    facebook: null,
    instagram: null,
    github: null,
    related_webs: [],
  },
  members: [],
});

describe("a ref", () => {
  it("tells an organization from a person, and where each one is", () => {
    assert.equal(subjectPath("an-pham"), "/people/an-pham");
    assert.equal(subjectPath(orgRef("harbor-labs")), "/orgs/harbor-labs");
    assert.equal(subjectPath("orgs/ngân hàng"), "/orgs/ng%C3%A2n%20h%C3%A0ng");
    assert.ok(isOrg("orgs/an-pham"));
    assert.ok(!isOrg("an-pham") && !isOrg("orgs"));
  });

  it("calls someone by the last word of their name, and an organization by all of it", () => {
    assert.equal(shortName("an-pham", " Phạm Hoài An "), "An");
    assert.equal(shortName("orgs/harbor-labs", "Harbor Labs"), "Harbor Labs");
  });
});

describe("asPerson", () => {
  it("lets one search find people and organizations, each under its ref", () => {
    const harbor = asPerson(org("harbor-labs", "Harbor Labs", ["HL"]));
    const person = { ...asPerson(org("x", "Mai Harbor")), slug: "mai-harbor", ref: undefined } as PersonSummary;
    person.properties = { ...person.properties, priority: 1 };
    const index = buildIndex([harbor, person]);
    const found = (query: string) => searchPeople(index, query).map((hit) => hit.person.slug);
    assert.deepEqual(found("harbor"), ["orgs/harbor-labs", "mai-harbor"]);
    assert.deepEqual(found("hl"), ["orgs/harbor-labs"]);
    assert.deepEqual(found("client"), ["mai-harbor", "orgs/harbor-labs"]); // equally good: nobody ranks an organization
  });
});
