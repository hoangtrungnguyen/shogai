import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { recentPeople, rememberPerson } from "../recent";
import { buildIndex, searchPeople, type PersonHit } from "../search";
import { usePeople } from "../state";
import type { PersonSummary } from "../types";
import { Avatar } from "./Avatar";
import { Icon } from "./Icon";
import { asHit, PersonResult } from "./PersonResult";

/** Rows shown at once; typing narrows the rest down. */
const MAX_OPTIONS = 50;

const composing = (e: KeyboardEvent) => e.nativeEvent.isComposing || e.keyCode === 229;

interface Props {
  /**
   * The chosen person's slug ("" for nobody). Leave it out for an "add someone" picker that
   * empties itself after each pick (e.g. adding people to the advisor's focus).
   */
  value?: string;
  onChange: (slug: string) => void;
  /** Slugs to leave out, e.g. people already added. */
  exclude?: string[];
  /** Accessible name of the input. */
  label: string;
  placeholder?: string;
}

/** Choose someone from your circle by typing part of their name or nickname (accents optional). */
export function PersonPicker({ value, onChange, exclude = [], label, placeholder }: Props) {
  const { people } = usePeople();
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [recent, setRecent] = useState<string[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const index = useMemo(() => buildIndex(people), [people]);
  const adding = value === undefined;
  const selected = adding ? undefined : people.find((p) => p.slug === value);
  const excludeKey = exclude.join("\n");
  const typed = query.trim().length > 0;

  const { options, recentCount, more } = useMemo(() => {
    const left = new Set(excludeKey ? excludeKey.split("\n") : []);
    const keep = (p: PersonSummary) => !left.has(p.slug);
    if (typed) {
      return { options: searchPeople(index, query, { filter: keep, limit: MAX_OPTIONS }), recentCount: 0, more: 0 };
    }
    // Nothing typed: people you opened lately, then everyone by name.
    const bySlug = new Map(people.map((p) => [p.slug, p]));
    const first = recent.flatMap((s) => {
      const p = bySlug.get(s);
      return p && keep(p) ? [p] : [];
    });
    const firstSlugs = new Set(first.map((p) => p.slug));
    const all = [...first, ...people.filter((p) => keep(p) && !firstSlugs.has(p.slug))];
    return {
      options: all.slice(0, MAX_OPTIONS).map(asHit),
      recentCount: first.length,
      more: Math.max(0, all.length - MAX_OPTIONS),
    };
  }, [typed, index, query, people, recent, excludeKey]);
  const current = Math.min(active, options.length - 1);

  useEffect(() => {
    if (open) listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [open, current, options]);

  function show() {
    if (open) return;
    setRecent(recentPeople());
    setQuery("");
    setActive(0);
    setOpen(true);
  }

  function pick(hit: PersonHit | undefined) {
    if (!hit) return;
    rememberPerson(hit.person.slug);
    onChange(hit.person.slug);
    setQuery("");
    setOpen(false);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) return show();
      if (options.length) setActive((current + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);
    } else if (e.key === "Enter" && open && !composing(e)) {
      e.preventDefault(); // never submit a surrounding form
      pick(options[current]);
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      e.stopPropagation();
      setQuery("");
      setOpen(false);
    }
  }

  const shownValue = open || adding ? query : (selected?.name ?? "");
  const hint = open && selected ? selected.name : (placeholder ?? "Type a name or nickname…");

  return (
    <div className={`picker${adding ? " adding" : ""}${open ? " open" : ""}`}>
      <div
        className="picker-box"
        onMouseDown={(e) => {
          // A click beside the input (on the avatar or icon) focuses it; the clear button just clears.
          if (e.target === inputRef.current) return;
          e.preventDefault();
          if (!(e.target as Element).closest("button")) inputRef.current?.focus();
        }}
      >
        {selected && !open ? (
          <Avatar person={selected} size={22} />
        ) : (
          <Icon name={adding ? "plus" : "search"} size={adding ? 14 : 16} />
        )}
        <input
          ref={inputRef}
          role="combobox"
          aria-label={label}
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && options[current] ? `${listId}-${current}` : undefined}
          value={shownValue}
          placeholder={hint}
          onFocus={show}
          onClick={show}
          onBlur={() => {
            setOpen(false);
            setQuery("");
          }}
          onChange={(e) => {
            setQuery(e.target.value);
            setActive(0);
            setOpen(true);
          }}
          onKeyDown={onKeyDown}
          autoComplete="off"
          spellCheck={false}
        />
        {selected && !open && (
          <button
            type="button"
            className="icon-btn tiny"
            title="Clear"
            aria-label={`Clear ${selected.name}`}
            onClick={() => onChange("")}
          >
            <Icon name="x" size={13} />
          </button>
        )}
      </div>

      {open && (
        <ul
          className="picker-list"
          id={listId}
          role="listbox"
          aria-label={label}
          ref={listRef}
          // Keep the focus in the input, so a pick (or scrolling the list) isn't lost to its blur.
          onMouseDown={(e) => e.preventDefault()}
        >
          {options.map((hit, i) => (
            <PickerRow
              key={hit.person.slug}
              id={`${listId}-${i}`}
              hit={hit}
              active={i === current}
              section={!typed && recentCount > 0 ? (i === 0 ? "Recent" : i === recentCount ? "Everyone" : null) : null}
              onHover={() => setActive(i)}
              onPick={() => pick(hit)}
            />
          ))}
          {!options.length && (
            <li className="picker-note" role="presentation">
              {typed ? `No one matches “${query.trim()}”.` : "No one left to add."}
            </li>
          )}
          {more > 0 && (
            <li className="picker-note" role="presentation">
              Type to search all {people.length} people.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

function PickerRow({
  id,
  hit,
  active,
  section,
  onHover,
  onPick,
}: {
  id: string;
  hit: PersonHit;
  active: boolean;
  section: string | null;
  onHover: () => void;
  onPick: () => void;
}) {
  return (
    <>
      {section && (
        <li className="pr-section" role="presentation">
          {section}
        </li>
      )}
      <li
        id={id}
        role="option"
        aria-selected={active}
        className={`pr-row${active ? " active" : ""}`}
        onMouseMove={onHover}
        onClick={onPick}
      >
        <PersonResult hit={hit} />
      </li>
    </>
  );
}
