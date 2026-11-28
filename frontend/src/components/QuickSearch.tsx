import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { recentPeople, rememberPerson } from "../recent";
import { buildIndex, searchPeople, type PersonHit } from "../search";
import { usePeople } from "../state";
import { Icon } from "./Icon";
import { asHit, PersonResult } from "./PersonResult";

const IS_MAC = /Mac|iPhone|iPad/.test(navigator.userAgent);
const MOD = IS_MAC ? "⌘" : "Ctrl";
const SHORTCUT = IS_MAC ? "⌘K" : "Ctrl+K";
const LIMIT = 8;

/** Enter while an input method (e.g. Vietnamese Telex) is composing a letter only confirms the letter. */
const composing = (e: KeyboardEvent) => e.nativeEvent.isComposing || e.keyCode === 229;

/**
 * Find someone in your circle from anywhere: ⌘K (Ctrl+K) or the sidebar button opens it. Type part of a
 * name or nickname (accents optional); Enter opens the profile, ⌘Enter adds info about them.
 */
export function QuickSearch() {
  const { people } = usePeople();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [recent, setRecent] = useState<string[]>([]);
  const listRef = useRef<HTMLUListElement>(null);
  const isOpen = useRef(false);
  const returnFocus = useRef<HTMLElement | null>(null);
  const index = useMemo(() => buildIndex(people), [people]);
  const typed = query.trim().length > 0;

  const hits = useMemo((): PersonHit[] => {
    if (typed) return searchPeople(index, query, { limit: LIMIT });
    const bySlug = new Map(people.map((p) => [p.slug, p]));
    return recent.flatMap((slug) => (bySlug.has(slug) ? [asHit(bySlug.get(slug)!)] : [])).slice(0, LIMIT);
  }, [typed, index, query, recent, people]);
  const current = Math.min(active, hits.length - 1);

  const show = useCallback(() => {
    if (isOpen.current) return;
    isOpen.current = true;
    // Where the focus goes back to when it closes (read now: the input takes the focus as it mounts).
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery("");
    setActive(0);
    setRecent(recentPeople());
    setOpen(true);
  }, []);

  const hide = useCallback(() => {
    if (!isOpen.current) return;
    isOpen.current = false;
    setOpen(false);
    returnFocus.current?.focus();
    returnFocus.current = null;
  }, []);

  // ⌘K / Ctrl+K opens and closes it from anywhere.
  useEffect(() => {
    function onKey(e: globalThis.KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (isOpen.current) hide();
        else show();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [show, hide]);

  useEffect(() => {
    listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [current, hits]);

  function go(hit: PersonHit | undefined, addInfo: boolean) {
    if (!hit) return;
    const slug = encodeURIComponent(hit.person.slug);
    rememberPerson(hit.person.slug);
    hide();
    navigate(addInfo ? `/consume?person=${slug}` : `/people/${slug}`);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (hits.length) setActive((current + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % hits.length);
    } else if (e.key === "Enter" && !composing(e)) {
      e.preventDefault();
      go(hits[current], e.metaKey || e.ctrlKey);
    } else if (e.key === "Escape") {
      e.preventDefault();
      hide();
    } else if (e.key === "Tab") {
      e.preventDefault(); // the input is the dialog's only stop
    }
  }

  return (
    <>
      <button
        type="button"
        className="qs-trigger"
        onClick={show}
        title={`Find someone by name or nickname (${SHORTCUT})`}
        aria-haspopup="dialog"
      >
        <Icon name="search" size={16} />
        <span className="qs-trigger-label">Find someone</span>
        <kbd>{SHORTCUT}</kbd>
      </button>

      {open &&
        createPortal(
          <div
            className="qs-backdrop"
            onMouseDown={(e) => {
              if (e.target === e.currentTarget) hide();
            }}
          >
            <div className="qs-panel" role="dialog" aria-modal="true" aria-label="Find someone">
              <label className="qs-input">
                <Icon name="search" size={18} />
                <input
                  autoFocus
                  role="combobox"
                  aria-label="Name or nickname"
                  aria-expanded={hits.length > 0}
                  aria-controls="qs-list"
                  aria-autocomplete="list"
                  aria-activedescendant={hits[current] ? `qs-option-${current}` : undefined}
                  placeholder="Name or nickname, accents optional"
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setActive(0);
                  }}
                  onKeyDown={onKeyDown}
                  autoComplete="off"
                  spellCheck={false}
                />
                <button type="button" className="qs-close" onClick={hide} title="Close (esc)" aria-label="Close">
                  <kbd>esc</kbd>
                </button>
              </label>

              {hits.length > 0 ? (
                <ul className="qs-list" id="qs-list" role="listbox" aria-label="People" ref={listRef}>
                  {!typed && (
                    <li className="pr-section" role="presentation">
                      Recent
                    </li>
                  )}
                  {hits.map((hit, i) => (
                    <li
                      key={hit.person.slug}
                      id={`qs-option-${i}`}
                      role="option"
                      aria-selected={i === current}
                      className={`pr-row${i === current ? " active" : ""}`}
                      onMouseMove={() => setActive(i)}
                      onClick={(e) => go(hit, e.metaKey || e.ctrlKey)}
                    >
                      <PersonResult hit={hit} avatar={32} />
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="qs-empty">
                  {typed
                    ? `No one in your circle matches “${query.trim()}”. Names, nicknames, relationships and tags are searched.`
                    : people.length
                      ? "Type a name or nickname. People you open show up here."
                      : "Your circle is empty: add someone on the People page."}
                </p>
              )}

              <div className="qs-foot" aria-hidden="true">
                <span>
                  <kbd>↑</kbd>
                  <kbd>↓</kbd> choose
                </span>
                <span>
                  <kbd>↵</kbd> open profile
                </span>
                <span>
                  <kbd>{MOD}</kbd>
                  <kbd>↵</kbd> add info
                </span>
              </div>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
