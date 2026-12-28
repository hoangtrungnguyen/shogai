// [[Links]] in a note or a profile (src/wikiLinks.ts), rendered with the app's Markdown library. Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { NoteLink } from "../src/types.ts";
import { importedName, linkText, openLink, remarkWikiLinks, unlinked } from "../src/wikiLinks.ts";

// Invented people only.
const links: NoteLink[] = [
  { target: "Đoàn Minh Khoa", to: { kind: "person", slug: "doan-minh-khoa", name: "Đoàn Minh Khoa" }, ambiguous: false },
  { target: "resources/deep-work", to: { kind: "resource", slug: "deep-work", name: "Deep Work" }, ambiguous: false },
  { target: "C# in Depth", to: { kind: "resource", slug: "My file", name: "C# in Depth" }, ambiguous: false },
  { target: "Harbor Labs", to: { kind: "org", slug: "harbor-labs", name: "Harbor Labs" }, ambiguous: false },
  { target: "orgs/harbor-labs", to: { kind: "org", slug: "harbor-labs", name: "Harbor Labs" }, ambiguous: false },
  { target: "Mai Chi", to: null, ambiguous: true },
];
const html = (text: string) =>
  renderToStaticMarkup(
    createElement(ReactMarkdown, { remarkPlugins: [remarkGfm, [remarkWikiLinks, { links }]], children: text }),
  );

describe("remarkWikiLinks", () => {
  it("links people and resources, with the shown text when there is one", () => {
    const out = html("**From** [[Đoàn Minh Khoa]], [[Đoàn Minh Khoa|Khoa]] & [[resources/deep-work]]; *[[C# in Depth]]*");
    assert.match(out, /<a href="\/people\/doan-minh-khoa"[^>]*class="wikilink to-person"[^>]*>Đoàn Minh Khoa<\/a>/);
    assert.match(out, />Khoa<\/a> &amp; <a href="\/resources\/deep-work"[^>]*>Deep Work<\/a>/);
    assert.match(out, /<em><a href="\/resources\/My%20file"[^>]*>C# in Depth<\/a><\/em>/);
    assert.ok(!out.includes("[["));
  });

  it("links organizations", () => {
    const link = /<a href="\/orgs\/harbor-labs" class="wikilink to-org" title="Organization: Harbor Labs">Harbor Labs<\/a>/g;
    assert.equal(html("[[Harbor Labs]] and [[orgs/harbor-labs]]").match(link)?.length, 2);
  });

  it("works in lists and tables, and leaves code and ordinary links alone", () => {
    assert.match(html("- [ ] ask [[Đoàn Minh Khoa]]"), /ask <a href="\/people/);
    assert.match(html("| a |\n|---|\n| [[Đoàn Minh Khoa\\|K]] |"), /<td><a [^>]*>K<\/a><\/td>/);
    assert.equal(html("`[[Mai Chi]]`"), "<p><code>[[Mai Chi]]</code></p>");
    assert.equal(html("[see [[x]] there](https://example.org)"), '<p><a href="https://example.org">see [[x]] there</a></p>');
    assert.equal(html("[[]] [[ ]] [s1]"), "<p>[[]] [[ ]] [s1]</p>");
  });

  it("offers to add what has no name yet, and doesn't guess between namesakes", () => {
    assert.match(html("[[Slow Work]]"), /<a href="\/resources\?new=Slow%20Work"[^>]*class="wikilink missing"/);
    assert.match(html("[[Mai Chi]]"), /^<p><span class="wikilink missing" title="[^"]*">Mai Chi<\/span><\/p>$/);
  });
});

describe("typing a link", () => {
  it("knows when the caret is in an unfinished link", () => {
    assert.deepEqual(openLink("see [[Mai C", 11), { start: 4, query: "Mai C" });
    assert.deepEqual(openLink("[[", 2), { start: 0, query: "" });
    assert.deepEqual(openLink("see [[Mai]]", 9), { start: 4, query: "Mai" }); // the caret went back in
    for (const text of ["see [[Mai]] ", "[[Mai|her", "[[Mai\nChi", "[Mai"]) assert.equal(openLink(text, text.length), null);
  });

  it("offers nothing in a file's frontmatter, where [[ is a list", () => {
    const head = "---\nname: Mai Chi\nsummary: [[Mai";
    assert.equal(openLink(`${head}\n---\n\n[[Hà`, head.length), null);
    assert.deepEqual(openLink(`${head}\n---\n\n[[Hà`, head.length + 10), { start: head.length + 6, query: "Hà" });
    assert.deepEqual(openLink("---\n[[Mai", 9), { start: 4, query: "Mai" }); // a rule, not frontmatter
  });

  it("writes the name, or the id when the name isn't enough", () => {
    const person = { kind: "person", slug: "mai-chi", name: "Mai Chi" } as const;
    assert.equal(linkText(person, ["Mai Chi", "Hà"]), "[[Mai Chi]]");
    assert.equal(linkText(person, ["Mai Chi", "mai  chi"]), "[[people/mai-chi|Mai Chi]]");
    assert.equal(linkText({ kind: "resource", slug: "a", name: "A [b]" }, ["A [b]"]), "[[resources/a|A b]]");
    assert.equal(linkText({ kind: "org", slug: "mai-chi", name: "Mai Chi" }, ["Mai Chi", "Mai Chi"]), "[[orgs/mai-chi|Mai Chi]]");
  });
});

describe("unlinked", () => {
  it("leaves the text a link shows", () => {
    assert.equal(unlinked("[[Mai Chi]] has [[resources/a|A]] [s1], [[ Hà | ]]"), "Mai Chi has A [s1], Hà");
  });
});

describe("importedName", () => {
  it("takes the frontmatter's name or title, else the file's name", () => {
    assert.equal(importedName("clip.md", '---\ntags: [x]\ntitle: "Deep Work"\n---\ntitle: no'), "Deep Work");
    assert.equal(importedName("My notes.v2.md", "# Hi\ntitle: no"), "My notes.v2");
    assert.equal(importedName("On Walking.PDF", ""), "On Walking");
  });
});
