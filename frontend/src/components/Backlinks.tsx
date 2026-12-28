import { Link } from "react-router-dom";
import type { LinkTarget } from "../types";
import { targetPath } from "../wikiLinks";
import { Icon } from "./Icon";

const ICONS: Record<LinkTarget["kind"], string> = { person: "user", org: "org", resource: "book" };

/** What links to the resource or the organization of a page. */
export function Backlinks({ items }: { items: LinkTarget[] }) {
  if (!items.length) return null;
  return (
    <section className="backlinks">
      <h2>Linked from</h2>
      <ul>
        {items.map((b) => (
          <li key={`${b.kind}/${b.slug}`}>
            <Link to={targetPath(b)}>
              <Icon name={ICONS[b.kind]} size={14} /> {b.name}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
