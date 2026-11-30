import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, ApiError } from "../api";
import {
  addDays,
  browserTimeZone,
  type CalendarPerson,
  DEFAULT_MINUTES,
  describeDue,
  endTime,
  type FollowUpFields,
  googleCalendarUrl,
  KIND_LABEL,
  quickDates,
  todayIso,
} from "../followUp";
import type { FollowUp, FollowUpKind, Person } from "../types";
import { Icon } from "./Icon";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));
const DURATIONS = [15, 30, 45, 60, 90, 120];

interface Draft {
  title: string;
  date: string;
  time: string;
  allDay: boolean;
  /** How long a check-in lasts. */
  minutes: number;
  note: string;
  /** Invite them to the check-in (when their email is known). */
  invite: boolean;
}

function freshDraft(kind: FollowUpKind, name: string, today: string): Draft {
  return {
    title: kind === "check-in" ? `Check in with ${name}` : "",
    date: addDays(today, 1),
    time: kind === "check-in" ? "10:00" : "09:00",
    allDay: false,
    minutes: DEFAULT_MINUTES[kind],
    note: "",
    invite: false,
  };
}

/** The draft as a follow-up: check-ins keep their end time; a promise is a reminder at one time. */
function fieldsOf(kind: FollowUpKind, d: Draft): FollowUpFields {
  const start = d.allDay || !d.time ? null : d.time;
  return {
    kind,
    title: d.title.trim(),
    date: d.date,
    start,
    end: start && kind === "check-in" ? endTime(start, d.minutes) : null,
    note: d.note.trim(),
  };
}

function FollowUpItem({
  item,
  today,
  busy,
  calendarUrl,
  onToggle,
  onDelete,
}: {
  item: FollowUp;
  today: string;
  busy: boolean;
  calendarUrl: string | null;
  onToggle: () => void;
  onDelete: () => void;
}) {
  const due = describeDue(item, today);
  return (
    <li className={`fu-item${item.done ? " done" : ""}${due.overdue ? " overdue" : ""}`}>
      <input
        type="checkbox"
        checked={item.done}
        disabled={busy}
        onChange={onToggle}
        aria-label={item.done ? `Reopen “${item.title}”` : `Done: “${item.title}”`}
        title={item.done ? "Done — click to reopen" : "Mark as done"}
      />
      <div className="fu-item-main min0">
        <span className="fu-item-title">{item.title}</span>
        <span className="fu-item-meta">
          <Icon name={item.kind === "promise" ? "bell" : "calendar"} size={13} />
          <span>{KIND_LABEL[item.kind]}</span>·<span>{due.date}</span>
          {due.time && (
            <>
              ·<span>{due.time}</span>
            </>
          )}
          {due.relative && !item.done && (
            <>
              ·<span className="fu-rel">{due.relative}</span>
            </>
          )}
        </span>
        {item.note && <span className="fu-item-note">{item.note}</span>}
      </div>
      {calendarUrl && (
        <a
          className="icon-btn tiny"
          href={calendarUrl}
          target="_blank"
          rel="noreferrer noopener"
          title="Add to Google Calendar"
          aria-label={`Add “${item.title}” to Google Calendar`}
        >
          <Icon name="calendar" size={15} />
        </a>
      )}
      <button
        type="button"
        className="icon-btn tiny danger"
        disabled={busy}
        onClick={onDelete}
        title="Delete"
        aria-label={`Delete “${item.title}”`}
      >
        <Icon name="trash" size={15} />
      </button>
    </li>
  );
}

/**
 * Follow up with someone: schedule a check-in or set a reminder for a promise, then add it to Google
 * Calendar (a new tab opens Google's "new event" page, filled in; you save it there). Follow-ups are kept
 * in the person's follow-ups.md; this dialog also lists them to tick off.
 */
export function FollowUpDialog({
  person,
  onClose,
  onSaved,
}: {
  person: Person;
  onClose: () => void;
  onSaved: (p: Person) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const titleRef = useRef<HTMLInputElement>(null);
  const today = useMemo(() => todayIso(), []);
  const timeZone = useMemo(() => browserTimeZone(), []);
  const [kind, setKind] = useState<FollowUpKind>("check-in");
  const [drafts, setDrafts] = useState<Record<FollowUpKind, Draft>>(() => ({
    "check-in": freshDraft("check-in", person.name, today),
    promise: freshDraft("promise", person.name, today),
  }));
  const [busy, setBusy] = useState<string | null>(null); // "add", "flag" or the id of a follow-up
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();

  const draft = drafts[kind];
  const set = (patch: Partial<Draft>) => setDrafts((d) => ({ ...d, [kind]: { ...d[kind], ...patch } }));
  const email = person.properties.email;
  const open = person.follow_ups.filter((f) => !f.done);
  const done = person.follow_ups.filter((f) => f.done);
  const ideas: [string, string][] = [
    ["Call", `Call ${person.name}`],
    ["Coffee", `Coffee with ${person.name}`],
    ["Message", `Message ${person.name}`],
    ["Meet up", `Meet up with ${person.name}`],
  ];

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) {
      dialog.showModal(); // modal: Esc closes it, and the page behind can't be clicked or tabbed to
      titleRef.current?.focus();
      titleRef.current?.select();
    }
  }, []);

  useEffect(() => {
    titleRef.current?.focus();
  }, [kind]);

  const close = () => ref.current?.close(); // fires `close`, which calls onClose

  function calendarPerson(invite: boolean): CalendarPerson {
    return {
      name: person.name,
      aliases: person.aliases,
      profileUrl: `${window.location.origin}/people/${encodeURIComponent(person.slug)}`,
      guest: invite ? email : null,
    };
  }

  function chooseKind(next: FollowUpKind) {
    setKind(next);
    setError(undefined);
    setNotice(undefined);
  }

  /** After a follow-up changed under us (follow-ups.md edited by hand), show the file as it is now. */
  async function recover(e: unknown) {
    setError(errMsg(e));
    if (e instanceof ApiError && e.status === 404) {
      try {
        onSaved(await api.person(person.slug));
      } catch {
        /* keep the error shown */
      }
    }
  }

  async function add(toCalendar: boolean) {
    const fields = fieldsOf(kind, draft);
    setError(undefined);
    setNotice(undefined);
    let blocked = false;
    if (toCalendar) {
      // Open the tab now, while the click still counts as the user's: after the save, browsers block it.
      const url = googleCalendarUrl(fields, calendarPerson(kind === "check-in" && draft.invite), timeZone);
      const tab = window.open(url, "_blank");
      if (tab) {
        try {
          tab.opener = null; // Google's page has no business with this one
        } catch {
          /* already on Google's origin */
        }
      } else blocked = true;
    }
    setBusy("add");
    try {
      const saved = await api.addFollowUp(person.slug, {
        kind,
        title: fields.title,
        date: fields.date!,
        start: fields.start,
        end: fields.end,
        note: fields.note,
      });
      onSaved(saved);
      setDrafts((d) => ({ ...d, [kind]: freshDraft(kind, person.name, today) }));
      setNotice(
        blocked
          ? "Added, but the browser blocked the Google Calendar tab: use the calendar button next to the follow-up."
          : toCalendar
            ? "Added. Google Calendar opened in a new tab: check the event there and save it."
            : "Added to your follow-ups. The calendar button next to it puts it in Google Calendar.",
      );
    } catch (e) {
      setError(`Couldn’t save the follow-up: ${errMsg(e)}`);
    } finally {
      setBusy(null);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    void add(true);
  }

  function saveOnly() {
    if (formRef.current?.reportValidity()) void add(false);
  }

  async function toggle(item: FollowUp) {
    setBusy(item.id);
    setError(undefined);
    setNotice(undefined);
    try {
      onSaved(await api.setFollowUpDone(person.slug, item.id, !item.done));
    } catch (e) {
      await recover(e);
    } finally {
      setBusy(null);
    }
  }

  async function remove(item: FollowUp) {
    if (!confirm(`Delete “${item.title}”? It is removed from follow-ups.md. To keep it as done, tick it instead.`)) return;
    setBusy(item.id);
    setError(undefined);
    setNotice(undefined);
    try {
      onSaved(await api.deleteFollowUp(person.slug, item.id));
    } catch (e) {
      await recover(e);
    } finally {
      setBusy(null);
    }
  }

  async function setFlag(on: boolean) {
    setBusy("flag");
    setError(undefined);
    try {
      onSaved(await api.updateProperties(person.slug, { follow_up: on }));
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(null);
    }
  }

  const row = (item: FollowUp) => (
    <FollowUpItem
      key={item.id}
      item={item}
      today={today}
      busy={busy !== null}
      calendarUrl={!item.done && item.date ? googleCalendarUrl(item, calendarPerson(false), timeZone) : null}
      onToggle={() => void toggle(item)}
      onDelete={() => void remove(item)}
    />
  );

  return (
    <dialog
      ref={ref}
      className="fu-dialog"
      aria-labelledby="fu-heading"
      onClose={onClose}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close(); // a click on the backdrop
      }}
    >
      <div className="fu-panel">
        <header className="fu-head">
          <h2 id="fu-heading" className="min0">
            Follow up with {person.name}
          </h2>
          <button type="button" className="icon-btn tiny" onClick={close} title="Close (esc)" aria-label="Close">
            <Icon name="x" size={16} />
          </button>
        </header>

        <div className="fu-body">
          <form ref={formRef} className="fu-form" onSubmit={submit}>
            <div className="segmented fu-kinds" role="group" aria-label="Kind of follow-up">
              <button
                type="button"
                className={kind === "check-in" ? "active" : ""}
                aria-pressed={kind === "check-in"}
                onClick={() => chooseKind("check-in")}
              >
                <Icon name="calendar" size={15} /> Schedule a check-in
              </button>
              <button
                type="button"
                className={kind === "promise" ? "active" : ""}
                aria-pressed={kind === "promise"}
                onClick={() => chooseKind("promise")}
              >
                <Icon name="bell" size={15} /> Remind a promise
              </button>
            </div>
            <p className="fu-hint">
              {kind === "check-in"
                ? "Plan the next time you talk or meet."
                : `Something you promised ${person.name}: get a reminder on the day.`}
            </p>

            <label className="field">
              <span>{kind === "check-in" ? "What" : "What you promised"}</span>
              <input
                ref={titleRef}
                required
                maxLength={200}
                value={draft.title}
                onChange={(e) => set({ title: e.target.value })}
                placeholder={kind === "check-in" ? `Coffee with ${person.name}` : "Send the book I mentioned"}
              />
            </label>
            {kind === "check-in" && (
              <div className="fu-chips" role="group" aria-label="Ideas">
                {ideas.map(([label, title]) => (
                  <button
                    key={label}
                    type="button"
                    className={`fu-chip${draft.title === title ? " active" : ""}`}
                    onClick={() => set({ title })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}

            <div className="fu-when">
              <label className="field fu-date">
                <span>{kind === "check-in" ? "When" : "Remind me on"}</span>
                <input type="date" required value={draft.date} onChange={(e) => set({ date: e.target.value })} />
              </label>
              <label className="field fu-time">
                <span>At</span>
                <input
                  type="time"
                  required={!draft.allDay}
                  disabled={draft.allDay}
                  value={draft.allDay ? "" : draft.time}
                  onChange={(e) => set({ time: e.target.value })}
                />
              </label>
              {kind === "check-in" && (
                <label className="field fu-length">
                  <span>For</span>
                  <select
                    disabled={draft.allDay}
                    value={draft.minutes}
                    onChange={(e) => set({ minutes: Number(e.target.value) })}
                  >
                    {DURATIONS.map((m) => (
                      <option key={m} value={m}>
                        {m < 60 ? `${m} min` : `${m / 60} h`}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="fu-allday">
                <input type="checkbox" checked={draft.allDay} onChange={(e) => set({ allDay: e.target.checked })} />
                All day
              </label>
            </div>
            <div className="fu-chips" role="group" aria-label="Quick dates">
              {quickDates(today).map((q) => (
                <button
                  key={q.label}
                  type="button"
                  className={`fu-chip${draft.date === q.date ? " active" : ""}`}
                  onClick={() => set({ date: q.date })}
                >
                  {q.label}
                </button>
              ))}
            </div>

            <label className="field">
              <span>
                Note <span className="fu-optional">optional</span>
              </span>
              <textarea
                rows={2}
                maxLength={2000}
                value={draft.note}
                onChange={(e) => set({ note: e.target.value })}
                placeholder={
                  kind === "check-in" ? "Where, what to ask, what to bring…" : "Details: a link, where it is, what you said…"
                }
              />
            </label>

            {kind === "check-in" && email && (
              <label className="fu-invite">
                <input type="checkbox" checked={draft.invite} onChange={(e) => set({ invite: e.target.checked })} />
                <span>
                  Invite {person.name} <span className="muted">({email})</span>
                  <span className="muted small"> · Google asks before it sends the invitation</span>
                </span>
              </label>
            )}

            {error && <p className="error-text">{error}</p>}
            {notice && (
              <p className="fu-notice" role="status">
                <Icon name="check" size={15} /> {notice}
              </p>
            )}
            <div className="actions">
              <button type="button" className="btn ghost" onClick={saveOnly} disabled={busy !== null}>
                Save only
              </button>
              <button type="submit" className="btn primary" disabled={busy !== null}>
                <Icon name="calendar" size={16} /> {busy === "add" ? "Saving…" : "Add to Google Calendar"}
              </button>
            </div>
          </form>

          <section className="fu-list" aria-label="Follow-ups">
            <h3>
              Open <span>{open.length}</span>
            </h3>
            {open.length ? (
              <ul className="fu-items">{open.map(row)}</ul>
            ) : (
              <p className="muted small">Nothing open. Schedule a check-in or note a promise above.</p>
            )}
            {done.length > 0 && (
              <details className="fu-done">
                <summary>
                  Done <span>{done.length}</span>
                </summary>
                <ul className="fu-items">{done.map(row)}</ul>
              </details>
            )}
          </section>
        </div>

        <footer className="fu-foot">
          {open.length ? (
            <span className="muted">
              <Icon name="flag" size={13} /> {person.name} stays on your follow-up list while a follow-up is open.
            </span>
          ) : (
            <label className="fu-flag">
              <input
                type="checkbox"
                checked={person.properties.follow_up}
                disabled={busy !== null}
                onChange={(e) => void setFlag(e.target.checked)}
              />
              Keep {person.name} on my follow-up list
            </label>
          )}
          <span className="muted grow fu-file" title={`people/${person.slug}/follow-ups.md in your data folder`}>
            Kept in <code>follow-ups.md</code>
          </span>
        </footer>
      </div>
    </dialog>
  );
}
