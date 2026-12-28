import { useMemo } from "react";
import ReactMarkdown, { defaultUrlTransform, type Components } from "react-markdown";
import { Link } from "react-router-dom";
import remarkGfm from "remark-gfm";
import { imageUrl, mediaUrl } from "../api";
import type { NoteLink, SourceRecord } from "../types";
import { remarkWikiLinks } from "../wikiLinks";

interface Props {
  text: string;
  /** Whom the text is about (a ref, see subjects.ts): resolves relative media links (media/x.jpg, ../media/x.jpg). */
  slug?: string;
  sources?: Map<string, SourceRecord>;
  onCite?: (sourceId: string) => void;
  /** Where the text's [[links]] lead. Without it, they stay as written. */
  links?: NoteLink[];
  className?: string;
}

// A link to another person's profile (References section): ../<slug>/profile.md or /people/<slug>.
const PROFILE_LINK_RE = /^(?:\.\.\/([^/?#]+)\/profile(?:\.md)?|\/people\/([^/?#]+)\/?)$/;

// A link to one of your resources or organizations, as the advisor writes it.
const APP_LINK_RE = /^\/(?:resources|orgs)\/[^/?#]+$/;

// [s3] or [s1, s4] -> one link per id, rendered as citation chips.
const CITE_RE = /\[\s*(s\d+(?:\s*[,;]\s*s\d+)*)\s*\]/gi;

function prepare(text: string, links: NoteLink[] = []): string {
  const named = new Set(links.filter((l) => l.to).map((l) => l.target));
  return text.replace(CITE_RE, (cite, ids: string, at: number) => {
    if (named.has(ids) && text[at - 1] === "[") return cite; // [[S3]]: something is called that
    return ids
      .split(/[,;]/)
      .map((raw) => {
        const id = raw.trim().toLowerCase();
        return `[${id}](#cite-${id})`;
      })
      .join(" ");
  });
}

export function Markdown({ text, slug, sources, onCite, links, className }: Props) {
  // A resource's note (no person) cites no sources: its [s1] stays as written.
  const prepared = useMemo(() => (links && !slug ? text : prepare(text, links)), [text, links, slug]);

  const components = useMemo<Components>(
    () => ({
      a({ href, children, className: cls, title }) {
        if (href && (cls?.includes("wikilink") || APP_LINK_RE.test(href))) {
          return (
            <Link to={href} className={cls} title={title}>
              {children}
            </Link>
          );
        }
        if (href?.startsWith("#cite-")) {
          const id = href.slice(6);
          const src = sources?.get(id);
          return (
            <button
              type="button"
              className="cite"
              title={src ? `${src.title}${src.summary ? " — " + src.summary : ""}` : `Source ${id}`}
              onClick={() => onCite?.(id)}
            >
              {id}
            </button>
          );
        }
        const sourceFile = href?.match(/(?:^|\/)sources\/s0*(\d+)-/i);
        if (sourceFile && onCite) {
          return (
            <button type="button" className="link-btn" onClick={() => onCite(`s${sourceFile[1]}`)}>
              {children}
            </button>
          );
        }
        const profile = href ? PROFILE_LINK_RE.exec(href) : null;
        if (profile) {
          const target = decodeURIComponent(profile[1] ?? profile[2]);
          return <Link to={`/people/${encodeURIComponent(target)}`}>{children}</Link>;
        }
        const external = !!href && /^https?:/i.test(href);
        return (
          <a href={href} {...(external ? { target: "_blank", rel: "noreferrer noopener" } : {})}>
            {children}
          </a>
        );
      },
      img({ src, alt }) {
        return <img src={typeof src === "string" ? src : undefined} alt={alt ?? ""} loading="lazy" />;
      },
      table({ children }) {
        return (
          <div className="table-wrap">
            <table>{children}</table>
          </div>
        );
      },
    }),
    [sources, onCite],
  );

  return (
    <div className={`md ${className ?? ""}`}>
      <ReactMarkdown
        remarkPlugins={links ? [remarkGfm, [remarkWikiLinks, { links }]] : [remarkGfm]}
        components={components}
        urlTransform={(url, key) => {
          // Images get a PNG preview for HEIC; links still open the original file.
          if (slug && /^(\.\.\/)?media\//.test(url)) return key === "src" ? imageUrl(slug, url) : mediaUrl(slug, url);
          return defaultUrlTransform(url);
        }}
      >
        {prepared}
      </ReactMarkdown>
    </div>
  );
}
