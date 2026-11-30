// Name search (src/search.ts). Run with `npm test` (Node ≥ 22.18 runs TypeScript as is).
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { buildIndex, EXACT, fold, foldWords, highlightParts, searchPeople, type PersonHit } from "../src/search.ts";
import type { PersonSummary } from "../src/types.ts";

function person(name: string, extra: Partial<PersonSummary> & { priority?: number } = {}): PersonSummary {
  const { priority = 4, ...rest } = extra;
  return {
    slug: fold(name).replace(/[^a-z0-9]+/g, "-"),
    name,
    relationship: "",
    aliases: [],
    tags: [],
    summary: "",
    avatar: null,
    created: "",
    updated: "",
    source_count: 0,
    properties: {
      priority,
      follow_up: false,
      phone: null,
      email: null,
      linkedin: null,
      facebook: null,
      instagram: null,
      github: null,
      blog: null,
      related_webs: [],
    },
    open_follow_ups: 0,
    next_follow_up: null,
    ...rest,
  };
}

const names = (hits: PersonHit[]) => hits.map((h) => h.person.name);
const search = (people: PersonSummary[], query: string, options = {}) =>
  searchPeople(buildIndex(people), query, options);

const circle = [
  person("Trương Bảo Ngọc"),
  person("Nguyễn Văn Đạt"),
  person("Nguyễn Thị Hằng"),
  person("Hoàng Thu Uyên"),
  person("Lê An Bình"),
  person("Anh Tuấn"),
  person("Hoàng Anh"),
];

describe("fold", () => {
  it("lowercases and drops accents, đ included", () => {
    assert.equal(fold("Nguyễn Văn Đạt"), "nguyen van dat");
    assert.equal(fold("TRƯƠNG BẢO NGỌC"), "truong bao ngoc");
  });

  it("reads decomposed text the same as composed text", () => {
    assert.equal(fold("Ngọc".normalize("NFD")), "ngoc");
  });

  it("folds letters that have no decomposition", () => {
    assert.equal(fold("Øystein Straße Łukasz"), "oystein strasse lukasz");
  });

  it("splits words on anything that isn't a letter or digit", () => {
    assert.deepEqual(foldWords("Trương Bảo-Ngọc (Ngọc), 1990"), ["truong", "bao", "ngoc", "ngoc", "1990"]);
  });
});

describe("searchPeople", () => {
  it("ignores accents and case", () => {
    for (const q of ["truong", "TRUONG", "Trương", "trương"]) {
      assert.deepEqual(names(search(circle, q)), ["Trương Bảo Ngọc"], q);
    }
    assert.deepEqual(names(search(circle, "dat")), ["Nguyễn Văn Đạt"]);
    assert.deepEqual(names(search(circle, "đạt")), ["Nguyễn Văn Đạt"]);
  });

  it("finds any word of the name, such as the given name", () => {
    assert.deepEqual(names(search(circle, "ngoc")), ["Trương Bảo Ngọc"]);
    assert.deepEqual(names(search(circle, "bao ngoc")), ["Trương Bảo Ngọc"]);
  });

  it("takes the words in any order", () => {
    assert.deepEqual(names(search(circle, "ngoc truong")), ["Trương Bảo Ngọc"]);
  });

  it("needs every word", () => {
    assert.deepEqual(search(circle, "ngoc hoang"), []);
  });

  it("matches the start of words, never the middle", () => {
    assert.deepEqual(names(search(circle, "uyen")), ["Hoàng Thu Uyên"]);
    assert.deepEqual(names(search(circle, "nguy")), ["Nguyễn Thị Hằng", "Nguyễn Văn Đạt"]);
  });

  it("ranks a whole word above the start of a longer one", () => {
    // "An" is a whole word of Lê An Bình; Anh Tuấn and Hoàng Anh only start with it.
    assert.deepEqual(names(search(circle, "an")), ["Lê An Bình", "Anh Tuấn", "Hoàng Anh"]);
  });

  it("ranks the whole name first, then names that start with the query", () => {
    const people = [person("Nguyễn Thị Linh"), person("Linh Trần"), person("Linh")];
    const hits = search(people, "linh");
    assert.deepEqual(names(hits), ["Linh", "Linh Trần", "Nguyễn Thị Linh"]);
    assert.equal(hits[0].score, EXACT);
  });

  it("prefers the name read from its start", () => {
    const people = [person("Bảo Trương"), person("Trương Bảo Ngọc")];
    assert.deepEqual(names(search(people, "truong ba")), ["Trương Bảo Ngọc", "Bảo Trương"]);
  });

  it("finds words typed without spaces", () => {
    const [hit] = search(circle, "baongoc");
    assert.equal(hit.person.name, "Trương Bảo Ngọc");
    assert.deepEqual(hit.ranges, [
      [7, 10],
      [11, 15],
    ]);
    assert.deepEqual(names(search(circle, "truongbao")), ["Trương Bảo Ngọc"]);
    assert.deepEqual(search(circle, "truongbo"), []);
  });

  it("finds initials", () => {
    assert.deepEqual(names(search(circle, "tbn")), ["Trương Bảo Ngọc"]);
    assert.deepEqual(names(search(circle, "nvd")), ["Nguyễn Văn Đạt"]);
  });

  it("finds aliases and says which one matched", () => {
    const people = [person("Nguyễn Thị Thanh Hương", { aliases: ["Bé Na"] })];
    const [hit] = search(people, "be na");
    assert.equal(hit.field, "alias");
    assert.equal(hit.alias, "Bé Na");
    assert.deepEqual(hit.ranges, [
      [0, 2],
      [3, 5],
    ]);
    assert.equal(search(people, "na")[0].alias, "Bé Na");
  });

  it("ranks a name above the same match on an alias", () => {
    const people = [person("Phạm Quân", { aliases: ["Na"] }), person("Na Lê")];
    const hits = search(people, "na");
    assert.deepEqual(names(hits), ["Phạm Quân", "Na Lê"]); // the whole alias "Na" beats the start of "Na Lê"
    assert.deepEqual(names(search([person("Na Phạm"), person("Lê Quân", { aliases: ["Na Lê"] })], "na")), [
      "Na Phạm",
      "Lê Quân",
    ]);
  });

  it("searches the relationship and tags below names", () => {
    const people = [
      person("Huy", { relationship: "designer at Vietcom", tags: ["climbing"] }),
      person("Linh", { relationship: "Huy's sister" }),
    ];
    assert.deepEqual(names(search(people, "huy")), ["Huy", "Linh"]);
    assert.equal(search(people, "climb")[0].field, "other");
    assert.deepEqual(names(search(people, "huy designer")), ["Huy"]);
    assert.deepEqual(search(people, "huy pilot"), []);
    assert.deepEqual(search(people, "designer", { meta: false }), []);
  });

  it("searches the summary only when asked, for words of 3 letters or more", () => {
    const people = [person("Minh", { summary: "Loves jazz and strong coffee." })];
    assert.deepEqual(search(people, "jazz"), []);
    assert.deepEqual(names(search(people, "jazz", { summary: true })), ["Minh"]);
    assert.deepEqual(search(people, "an", { summary: true }), []);
    assert.deepEqual(names(search(people, "minh coffee", { summary: true })), ["Minh"]);
  });

  it("breaks ties by priority, then name", () => {
    const people = [person("Ngọc Lan"), person("Ngọc Hà", { priority: 1 }), person("Ngọc Anh")];
    assert.deepEqual(names(search(people, "ngoc")), ["Ngọc Hà", "Ngọc Anh", "Ngọc Lan"]);
    const reversed = search(people, "ngoc", { tieBreak: (a: PersonSummary, b: PersonSummary) => b.name.localeCompare(a.name) });
    assert.deepEqual(names(reversed), ["Ngọc Lan", "Ngọc Hà", "Ngọc Anh"]);
  });

  it("filters before the limit", () => {
    const hits = search(circle, "nguyen", { filter: (p: PersonSummary) => p.name !== "Nguyễn Thị Hằng", limit: 1 });
    assert.deepEqual(names(hits), ["Nguyễn Văn Đạt"]);
    assert.equal(search(circle, "hoang", { limit: 1 }).length, 1);
  });

  it("matches no one for an empty query", () => {
    assert.deepEqual(search(circle, ""), []);
    assert.deepEqual(search(circle, "  -- "), []);
  });
});

describe("highlightParts", () => {
  const parts = (name: string, query: string) => {
    const [hit] = search([person(name)], query);
    return highlightParts(hit.alias ?? hit.person.name, hit.ranges);
  };

  it("marks what matched in the name as written", () => {
    assert.deepEqual(parts("Trương Bảo Ngọc", "tru"), [
      { text: "Trư", hit: true },
      { text: "ơng Bảo Ngọc", hit: false },
    ]);
    assert.deepEqual(parts("Nguyễn Văn Đạt", "dat"), [
      { text: "Nguyễn Văn ", hit: false },
      { text: "Đạt", hit: true },
    ]);
  });

  it("marks each matched word", () => {
    assert.deepEqual(parts("Trương Bảo Ngọc", "ngoc tr"), [
      { text: "Tr", hit: true },
      { text: "ương Bảo ", hit: false },
      { text: "Ngọc", hit: true },
    ]);
  });

  it("works on decomposed names", () => {
    assert.deepEqual(parts("Ngọc Hà".normalize("NFD"), "ha"), [
      { text: "Ngọc ", hit: false },
      { text: "Hà", hit: true },
    ]);
  });
});
