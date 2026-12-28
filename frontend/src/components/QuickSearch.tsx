import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { IS_MAC } from "../platform";
import { recentPeople, rememberPerson } from "../recent";
import { buildIndex, fold, foldWords, searchPeople, type PersonHit } from "../search";
import { usePeople } from "../state";
import { subjectPath } from "../subjects";
import type { NoteHit } from "../types";
import { Icon } from "./Icon";
import { NoteResult } from "./NoteResult";
import { asHit, PersonResult } from "./PersonResult";

const MOD = IS_MAC ? "⌘" : "Ctrl";
const SHORTCUT = IS_MAC ? "⌘K" : "Ctrl+K";
const LIMIT = 8;
/** Notes are searched on the server (their text isn't loaded here) once you typed this many letters… */
const NOTE_MIN_LETTERS = 3;
/** …and stopped typing for this long (ms). */
const NOTE_DELAY = 150;
const NOTE_LIMIT = 6;

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** Enter while an input method (e.g. Vietnamese Telex) is composing a letter only confirms the letter. */
const composing = (e: KeyboardEvent) => e.nativeEvent.isComposing || e.keyCode === 229;

type Option = { kind: "person"; hit: PersonHit } | { kind: "note"; hit: NoteHit };

/**
 * Find someone in your circle, or an organization, from anywhere: ⌘K (Ctrl+K) or the sidebar button opens it. Type
 * part of a name or nickname (accents optional): they show up at once, the notes that mention it below them.
 * Enter opens the profile or the note, ⌘Enter adds info about them.
 */
export function QuickSearch() {
  const { everyone: people } = usePeople();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [recent, setRecent] = useState<string[]>([]);
  const [notes, setNotes] = useState<{ query: string; hits: NoteHit[] } | null>(null);
  const [notesBusy, setNotesBusy] = useState(false);
  const [notesError, setNotesError] = useState<string>();
  const listRef = useRef<HTMLUListElement>(null);
  const isOpen = useRef(false);
  const returnFocus = useRef<HTMLElement | null>(null);
  const index = useMemo(() => buildIndex(people), [people]);
  const typed = query.trim().length > 0;
  const noteQuery = query.trim();
  const searchesNotes = foldWords(noteQuery).join("").length >= NOTE_MIN_LETTERS;

  const hits = useMemo((): PersonHit[] => {
    if (typed) return searchPeople(index, query, { limit: LIMIT });
    const bySlug = new Map(people.map((p) => [p.slug, p]));
    return recent.flatMap((slug) => (bySlug.has(slug) ? [asHit(bySlug.get(slug)!)] : [])).slice(0, LIMIT);
  }, [typed, index, query, recent, people]);

  // The notes, searched a moment after the last keystroke. Each new query aborts the request before it, and
  // a response that arrives anyway is dropped, so what's listed is never older than what's on its way.
  useEffect(() => {
    if (!open || !searchesNotes) {
      setNotes(null);
      setNotesBusy(false);
      setNotesError(undefined);
      return;
    }
    setNotesBusy(true);
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => {
      api.searchNotes(noteQuery, NOTE_LIMIT, ctrl.signal).then(
        (res) => {
          if (ctrl.signal.aborted) return;
          setNotes({ query: noteQuery, hits: res.results });
          setNotesError(undefined);
          setNotesBusy(false);
        },
        (e) => {
          if (ctrl.signal.aborted) return;
          setNotes(null);
          setNotesError(errMsg(e));
          setNotesBusy(false);
        },
      );
    }, NOTE_DELAY);
    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [open, noteQuery, searchesNotes]);

  // While the next results load, the last ones stay (dimmed) if you're still typing the same words.
  const noteHits = useMemo((): NoteHit[] => {
    if (!notes || !searchesNotes) return [];
    if (notes.query === noteQuery) return notes.hits;
    const [was, now] = [fold(notes.query), fold(noteQuery)];
    return now.startsWith(was) || was.startsWith(now) ? notes.hits : [];
  }, [notes, noteQuery, searchesNotes]);
  const notesStale = noteHits.length > 0 && notes?.query !== noteQuery;

  // One list for the arrow keys: the people, then the notes.
  const options = useMemo(
    (): Option[] => [
      ...hits.map((hit) => ({ kind: "person" as const, hit })),
      ...noteHits.map((hit) => ({ kind: "note" as const, hit })),
    ],
    [hits, noteHits],
  );
  const current = Math.min(active, options.length - 1);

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
  }, [current, options]);

  function go(option: Option | undefined, addInfo: boolean) {
    if (!option) return;
    const ref = option.kind === "person" ? option.hit.person.slug : option.hit.person;
    rememberPerson(ref);
    hide();
    if (addInfo) navigate(`/consume?person=${encodeURIComponent(ref)}`);
    else if (option.kind === "note" && option.hit.source_id)
      navigate(`${subjectPath(ref)}?${new URLSearchParams({ tab: "sources", source: option.hit.source_id })}`);
    else navigate(subjectPath(ref));
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (options.length) setActive((current + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);
    } else if (e.key === "Enter" && !composing(e)) {
      e.preventDefault();
      go(options[current], e.metaKey || e.ctrlKey);
    } else if (e.key === "Escape") {
      e.preventDefault();
      hide();
    } else if (e.key === "Tab") {
      e.preventDefault(); // the input is the dialog's only stop
    }
  }

  function emptyText(): string {
    if (!typed)
      return people.length
        ? "Type a name or nickname. The people and organizations you open show up here."
        : "Your circle is empty: add someone on the People page.";
    const q = `“${noteQuery}”`;
    if (!searchesNotes)
      return `No one in your circle matches ${q}. Names, nicknames, relationships and tags are searched, and notes from ${NOTE_MIN_LETTERS} letters on.`;
    if (notesError) return `No one in your circle matches ${q}, and your notes couldn’t be searched: ${notesError}`;
    if (notesBusy) return `No one in your circle matches ${q}. Looking through your notes…`;
    return `Nothing matches ${q}: no one in your circle is called that, and no note mentions it.`;
  }

  const row = (i: number) => ({
    id: `qs-option-${i}`,
    role: "option",
    "aria-selected": i === current,
    onMouseMove: () => setActive(i),
    onClick: (e: MouseEvent) => go(options[i], e.metaKey || e.ctrlKey),
  });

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
                  aria-expanded={options.length > 0}
                  aria-controls="qs-list"
                  aria-autocomplete="list"
                  aria-activedescendant={options[current] ? `qs-option-${current}` : undefined}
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

              {options.length > 0 ? (
                <ul className="qs-list" id="qs-list" role="listbox" aria-label="People and notes" ref={listRef}>
                  {!typed && (
                    <li className="pr-section" role="presentation">
                      Recent
                    </li>
                  )}
                  {hits.map((hit, i) => (
                    <li key={hit.person.slug} className={`pr-row${i === current ? " active" : ""}`} {...row(i)}>
                      <PersonResult hit={hit} avatar={32} />
                    </li>
                  ))}
                  {noteHits.length > 0 && (
                    <li className="pr-section" role="presentation">
                      In notes
                    </li>
                  )}
                  {noteHits.map((hit, j) => {
                    const i = hits.length + j;
                    return (
                      <li
                        key={`${hit.person}/${hit.source_id ?? "profile"}`}
                        className={`pr-row qs-note${i === current ? " active" : ""}${notesStale ? " stale" : ""}`}
                        {...row(i)}
                      >
                        <NoteResult hit={hit} />
                      </li>
                    );
                  })}
                  {notesError && (
                    <li className="qs-note-error" role="presentation">
                      Couldn’t search your notes: {notesError}
                    </li>
                  )}
                </ul>
              ) : (
                <p className="qs-empty">{emptyText()}</p>
              )}

              <div className="qs-foot" aria-hidden="true">
                <span>
                  <kbd>↑</kbd>
                  <kbd>↓</kbd> choose
                </span>
                <span>
                  <kbd>↵</kbd> {options[current]?.kind === "note" ? "open note" : "open profile"}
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
