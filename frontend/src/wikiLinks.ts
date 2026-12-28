/**
 * [[Links]] in a resource's note, or in what you write about a person or an organization, as in Obsidian: [[Name]],
 * [[Name|shown text]] or [[Name#Heading]] point at a person, an organization or a resource. The backend works out
 * where each one leads (backend/shogai/resources.py); this module turns them into links in the rendered text, and
 * helps to type them.
 *
 * Keep this module free of runtime imports: its tests run it in Node (`npm test`).
 */
import type { LinkTarget, NoteLink } from "./types";

const LINK_RE = /\[\[([^\[\]|\n]+)(?:\|([^\[\]\n]*))?\]\]/g;

/** What ids start with, in links and in the app's addresses. */
const FOLDERS: Record<LinkTarget["kind"], string> = { person: "people", org: "orgs", resource: "resources" };
const TITLES: Record<LinkTarget["kind"], string> = { person: "Profile", org: "Organization", resource: "Resource" };

/** Where a link target is in the app. */
export const targetPath = (to: Pick<LinkTarget, "kind" | "slug">): string =>
  `/${FOLDERS[to.kind]}/${encodeURIComponent(to.slug)}`;

/** A text without the brackets of its [[links]], where it is shown as plain text. */
export const unlinked = (text: string): string =>
  text.replace(LINK_RE, (_link, target: string, shown?: string) => shown?.trim() || target.trim());

/* --------------------------------------------------------------- rendering */

/** The parts of a Markdown syntax tree (mdast) this module reads and writes. */
interface Node {
  type: string;
  value?: string;
  url?: string;
  children?: Node[];
  data?: { hName?: string; hProperties?: Record<string, unknown> };
}

function linkNode(target: string, shown: string | undefined, link: NoteLink | undefined): Node {
  const byId = /^(?:people|orgs|resources)\//.test(target);
  const text = shown?.trim() || (byId && link?.to?.name) || target;
  const children = [{ type: "text", value: text }];
  if (link?.to) {
    const title = `${TITLES[link.to.kind]}: ${link.to.name}`;
    const hProperties = { className: ["wikilink", `to-${link.to.kind}`], title };
    return { type: "link", url: targetPath(link.to), data: { hProperties }, children };
  }
  if (link?.ambiguous) {
    const title = `More than one person, organization or resource is called “${target}”. Edit the note and pick one from the list.`;
    const data = { hName: "span", hProperties: { className: ["wikilink", "missing"], title } };
    return { type: "emphasis", data, children }; // hName makes it a plain <span>
  }
  const title = `Nothing is called “${target}” yet. Click to add it as a resource.`;
  const hProperties = { className: ["wikilink", "missing"], title };
  return { type: "link", url: `/resources?new=${encodeURIComponent(target)}`, data: { hProperties }, children };
}

/** A remark plugin that makes [[links]] clickable. Code, and the text of ordinary links, stay as written. */
export function remarkWikiLinks({ links }: { links: NoteLink[] }) {
  const known = new Map(links.map((l) => [l.target, l]));
  const visit = (node: Node) => {
    if (!node.children || node.type === "link" || node.type === "linkReference") return;
    node.children = node.children.flatMap((child) => {
      if (child.type !== "text") {
        visit(child);
        return [child];
      }
      const text = child.value ?? "";
      const out: Node[] = [];
      let end = 0;
      for (const m of text.matchAll(LINK_RE)) {
        const target = m[1].trim();
        if (!target) continue;
        if (m.index > end) out.push({ type: "text", value: text.slice(end, m.index) });
        out.push(linkNode(target, m[2], known.get(target)));
        end = m.index + m[0].length;
      }
      if (!end) return [child];
      if (end < text.length) out.push({ type: "text", value: text.slice(end) });
      return out;
    });
  };
  return (tree: unknown) => visit(tree as Node);
}

/* ------------------------------------------------------------------ typing */

// A file's frontmatter, up to where it ends: [[ is a list there (YAML), not a link.
const FRONT_RE = /^\uFEFF?---[ \t]*\r?\n(?:[\s\S]*?\r?\n)??---[ \t]*(?=\r?\n|$)/;

/** The link being typed at the caret: where its [[ starts and what follows it, or null. */
export function openLink(text: string, caret: number): { start: number; query: string } | null {
  const m = /\[\[([^\[\]|\n]{0,80})$/.exec(text.slice(0, caret));
  if (!m || m.index < (FRONT_RE.exec(text)?.[0].length ?? 0)) return null;
  return { start: m.index, query: m[1] };
}

const same = (name: string) => name.normalize("NFC").toLowerCase().split(/\s+/).filter(Boolean).join(" ");

/** The link to write for a target: its name, or its id when something else has that name too. */
export function linkText(to: LinkTarget, names: string[]): string {
  const taken = names.filter((n) => same(n) === same(to.name)).length > 1;
  if (!taken && !/[[\]|]/.test(to.name)) return `[[${to.name}]]`;
  return `[[${FOLDERS[to.kind]}/${to.slug}|${to.name.replace(/[[\]|\s]+/g, " ").trim()}]]`;
}

/** The name a file gives its resource: `name` or `title` in a Markdown file's frontmatter, or the file name. */
export function importedName(fileName: string, text: string): string {
  const front = /^\uFEFF?---[ \t]*\r?\n([\s\S]*?)\r?\n---/.exec(text)?.[1] ?? "";
  const named = /^(?:name|title):[ \t]*(["']?)(.+?)\1[ \t]*\r?$/m.exec(front)?.[2];
  return named ?? fileName.replace(/\.(?:md|markdown|txt|pdf)$/i, "");
}
