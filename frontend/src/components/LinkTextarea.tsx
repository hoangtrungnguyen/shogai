import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type TextareaHTMLAttributes,
} from "react";
import { api } from "../api";
import { buildIndex, searchPeople, type PersonHit } from "../search";
import { usePeople } from "../state";
import { asPerson } from "../subjects";
import type { LinkTarget, PersonSummary, ResourceSummary } from "../types";
import { DEFAULT_PRIORITY } from "../util";
import { linkText, openLink } from "../wikiLinks";
import { Highlight } from "./Highlight";
import { Icon } from "./Icon";
import { asHit, PersonResult } from "./PersonResult";

const LIMIT = 8;
const LIST_WIDTH = 320;
const LIST_HEIGHT = 340; // .picker-list's max-height
const TOP_BAR = 70;

const composing = (e: KeyboardEvent) => e.nativeEvent.isComposing || e.keyCode === 229;

/** A resource in the shape the name search takes, so all kinds are found and ranked the same way. */
const searchable = (r: ResourceSummary) =>
  ({
    slug: r.slug,
    name: r.name,
    aliases: [],
    tags: [],
    relationship: "",
    summary: "",
    properties: { priority: DEFAULT_PRIORITY },
  }) as unknown as PersonSummary;

/** Where a character of a textarea is drawn (its line's top and bottom), from the textarea's top left corner. */
function caretPoint(area: HTMLTextAreaElement, at: number): { top: number; bottom: number; left: number } {
  const style = getComputedStyle(area);
  const copy = document.createElement("div");
  for (const p of ["font", "letterSpacing", "lineHeight", "padding", "tabSize", "wordSpacing"] as const)
    copy.style[p] = style[p];
  Object.assign(copy.style, {
    position: "absolute",
    visibility: "hidden",
    boxSizing: "border-box",
    width: `${area.clientWidth}px`,
    whiteSpace: "pre-wrap",
    overflowWrap: "break-word",
  });
  copy.textContent = area.value.slice(0, at);
  const mark = document.createElement("span");
  mark.textContent = "\u200b";
  copy.append(mark);
  document.body.append(copy);
  const top = mark.offsetTop - area.scrollTop;
  const point = { top, bottom: top + mark.offsetHeight, left: mark.offsetLeft };
  copy.remove();
  return point;
}

/** Where the list for a [[ goes: under its line, or above it when only there is room. Null: it is out of sight. */
function placeList(area: HTMLTextAreaElement, start: number): CSSProperties | null {
  const { top, bottom, left } = caretPoint(area, start);
  if (bottom <= 0 || top >= area.clientHeight) return null;
  const y = area.getBoundingClientRect().top;
  const up = window.innerHeight - y - bottom < LIST_HEIGHT && y + top > LIST_HEIGHT + TOP_BAR;
  return {
    width: LIST_WIDTH,
    left: Math.max(0, Math.min(left, area.clientWidth - LIST_WIDTH)),
    ...(up ? { top: "auto", bottom: area.offsetHeight - top + 4 } : { top: bottom + 4 }),
  };
}

interface Props extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "onChange"> {
  value: string;
  onChange: (text: string) => void;
}

/** A textarea that offers people, organizations and resources by name once you type [[. */
export function LinkTextarea({ value, onChange, onKeyDown, ...rest }: Props) {
  const { people, orgs } = usePeople();
  const [resources, setResources] = useState<ResourceSummary[]>([]);
  const listId = useId();
  const area = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const dismissed = useRef<number | null>(null); // the [[ whose list Escape closed
  const [open, setOpen] = useState<{ start: number; query: string; style: CSSProperties } | null>(null);
  const [active, setActive] = useState(0);

  useEffect(() => {
    let live = true;
    api.resources().then(
      (all) => live && setResources(all),
      () => {}, // people are still offered
    );
    return () => {
      live = false;
    };
  }, []);

  const { index, targets, names } = useMemo(() => {
    const targets = new Map<PersonSummary, LinkTarget>();
    for (const p of people) targets.set(p, { kind: "person", slug: p.slug, name: p.name });
    for (const o of orgs) targets.set(asPerson(o), { kind: "org", slug: o.slug, name: o.name });
    for (const r of resources) targets.set(searchable(r), { kind: "resource", slug: r.slug, name: r.name });
    return {
      targets,
      index: buildIndex([...targets.keys()]),
      names: [...targets.values()].map((t) => t.name).concat([...people, ...orgs].flatMap((s) => s.aliases)),
    };
  }, [people, orgs, resources]);

  const query = open?.query.trim();
  const hits = useMemo<PersonHit[]>(() => {
    if (query === undefined) return [];
    if (query) return searchPeople(index, query, { meta: false, limit: LIMIT });
    // Nothing typed: the resources you edited last, a few organizations, then people.
    const some = (kind: LinkTarget["kind"], n: number) =>
      [...targets.keys()].filter((x) => targets.get(x)!.kind === kind).slice(0, n);
    return [...some("resource", 3), ...some("org", 2), ...some("person", LIMIT)].slice(0, LIMIT).map(asHit);
  }, [index, targets, query]);
  const current = Math.min(active, hits.length - 1);

  useEffect(() => {
    list.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [current, hits]);

  function track() {
    const el = area.current;
    if (!el) return;
    const found = el.selectionStart === el.selectionEnd ? openLink(el.value, el.selectionStart) : null;
    if (!found) dismissed.current = null;
    if (!found || found.start === dismissed.current) return setOpen(null);
    if (found.start === open?.start && found.query === open.query) return;
    const style = placeList(el, found.start);
    setOpen(style && { ...found, style });
    setActive(0);
  }

  /** The text scrolled, as it does when you type at its edge: the list goes along. */
  function follow() {
    const style = open && area.current && placeList(area.current, open.start);
    setOpen(style && open && { ...open, style });
  }

  function pick(hit: PersonHit | undefined) {
    const el = area.current;
    const target = hit && targets.get(hit.person);
    if (!el || !open || !target) return;
    const closed = el.value.startsWith("]]", el.selectionEnd) ? 2 : 0;
    const text = linkText(target, names);
    el.focus();
    el.setSelectionRange(open.start, el.selectionEnd + closed);
    // insertText keeps ⌘Z working, and fires the change event; setRangeText is for browsers without it.
    if (!document.execCommand("insertText", false, text)) {
      el.setRangeText(text, el.selectionStart, el.selectionEnd, "end");
      onChange(el.value);
    }
    setOpen(null);
  }

  function keyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (open && !composing(e)) {
      const step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
      const choose = (e.key === "Enter" || e.key === "Tab") && !e.metaKey && !e.ctrlKey && !e.shiftKey;
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation(); // it closes the list, not the form or dialog around it
        dismissed.current = open.start;
        return setOpen(null);
      }
      if (hits.length && (step || choose)) {
        e.preventDefault();
        return step ? setActive((current + step + hits.length) % hits.length) : pick(hits[current]);
      }
    }
    onKeyDown?.(e);
  }

  return (
    <div className="link-area">
      <textarea
        {...rest}
        ref={area}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          track();
        }}
        onSelect={track}
        onScroll={follow}
        onBlur={() => setOpen(null)}
        onKeyDown={keyDown}
        aria-autocomplete="list"
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && hits.length ? `${listId}-${current}` : undefined}
      />
      {open && (
        <ul
          className="picker-list link-list"
          id={listId}
          ref={list}
          role="listbox"
          aria-label="Link to a person, an organization or a resource"
          style={open.style}
          onMouseDown={(e) => e.preventDefault()} // the focus stays in the note
        >
          {hits.map((hit, i) => {
            const target = targets.get(hit.person)!;
            return (
              <li
                key={`${target.kind}/${target.slug}`}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === current}
                className={`pr-row${i === current ? " active" : ""}`}
                onMouseMove={() => setActive(i)}
                onClick={() => pick(hit)}
              >
                {target.kind !== "resource" ? (
                  <PersonResult hit={hit} />
                ) : (
                  <>
                    <span className="kind-badge k-audio">
                      <Icon name="book" size={15} />
                    </span>
                    <span className="pr-text min0">
                      <span className="pr-name truncate">
                        <Highlight text={target.name} ranges={hit.ranges} />
                      </span>
                      <span className="pr-sub">Resource</span>
                    </span>
                  </>
                )}
              </li>
            );
          })}
          {!hits.length && (
            <li className="picker-note" role="presentation">
              {query ? `Nothing is called “${query}” yet. You can still link to it and add it later.` : "Type a name."}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
