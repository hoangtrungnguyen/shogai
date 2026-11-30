"""Follow-ups: check-ins you schedule with someone, and promises to keep.

Each person's follow-ups are a Markdown task list next to their profile, ``people/<slug>/follow-ups.md``::

    # Follow-ups with Linh Tran

    - [ ] 2026-12-05 10:00–10:30 · Check-in: Coffee at The Workshop — ask about the new job
    - [ ] 2026-12-10 09:00 · Promise: Send her the 80/20 book
    - [x] 2026-11-20 · Check-in: Call after the move

One task per follow-up: a checkbox (ticked when done), the date, an optional time or time range (none means
all day), the kind (``Check-in:`` or ``Promise:``), what it is, and an optional note after " — ". The file is
the user's too: tick boxes or edit lines in any editor (Obsidian shows a task list). Lines that are not tasks
(the heading, notes) are kept as they are. Gemini never reads or rewrites this file.

This module only reads and writes the text; the Store does the file I/O.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any

FOLLOW_UPS_FILE = "follow-ups.md"
KINDS = ("check-in", "promise")
KIND_LABELS = {"check-in": "Check-in", "promise": "Promise"}
MAX_TITLE = 200
MAX_NOTE = 2000
NOTE_SEP = " — "

_TASK_RE = re.compile(r"^\s*[-*+]\s+\[(?P<mark>[ xX])\]\s+(?P<text>\S.*?)\s*$")
_WHEN_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:[ T]+(?P<start>\d{1,2}[:h.]\d{2})(?:\s*[-–—]\s*(?P<end>\d{1,2}[:h.]\d{2}))?)?"
    r"(?:\s*[·•|]\s*|\s+|$)"
)
_KIND_RE = re.compile(r"^(?P<kind>check[- ]?in|promised?)\s*:\s*", re.I)
_TIME_RE = re.compile(r"^(\d{1,2})[:h.](\d{2})$")
_MARK_RE = re.compile(r"\[[ xX]\]")


class FollowUpError(ValueError):
    """A follow-up that can't be written (the API answers 422)."""


@dataclass
class FollowUp:
    id: str  # from the task's text (not its checkbox), so ticking it keeps the id
    kind: str  # "check-in" | "promise"
    title: str
    date: str | None  # YYYY-MM-DD; None when a hand-written task has no date
    start: str | None  # HH:MM (24 h); None means all day
    end: str | None  # HH:MM
    note: str
    done: bool
    line: int  # 1-based line in follow-ups.md

    @property
    def open(self) -> bool:
        return not self.done

    def due_key(self) -> tuple[str, str]:
        """Sorts open follow-ups by when they're due; undated ones last."""
        return (self.date or "9999-99-99", self.start or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "date": self.date,
            "start": self.start,
            "end": self.end,
            "note": self.note,
            "done": self.done,
        }

    def describe(self) -> str:
        """One line for the advisor: "2026-12-05 10:00 · check-in: Coffee — ask about the job"."""
        when = " ".join(x for x in (self.date, self.start) if x) or "no date"
        note = f"{NOTE_SEP}{self.note}" if self.note else ""
        return f"{when} · {self.kind}: {self.title}{note}"


def _clean(text: Any) -> str:
    """One line of text: control characters and runs of spaces become one space."""
    return " ".join("".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in str(text or "")).split())


def clean_time(value: Any) -> str | None:
    """'9:05', '09h05' or '09.05' -> '09:05'; blank -> None. Raises FollowUpError when it isn't a time."""
    text = str(value or "").strip()
    if not text:
        return None
    m = _TIME_RE.match(text)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise FollowUpError(f"{text!r} is not a time of day (HH:MM, 24-hour).")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _time_or_none(value: str | None) -> str | None:
    try:
        return clean_time(value)
    except FollowUpError:
        return None


def _date_or_none(value: str) -> str | None:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def parse_task(text: str) -> tuple[str, str | None, str | None, str | None, str, str]:
    """A task's text (after the checkbox) -> (kind, date, start, end, title, note). Lenient: hand-written
    tasks may leave out the time, the kind or even the date; a task without a kind is a check-in."""
    rest = text.strip()
    day = start = end = None
    m = _WHEN_RE.match(rest)
    if m and (day := _date_or_none(m.group("date"))):
        start = _time_or_none(m.group("start"))
        end = _time_or_none(m.group("end")) if start else None
        rest = rest[m.end():].strip()
    kind = "check-in"
    k = _KIND_RE.match(rest)
    if k:
        kind = "promise" if k.group("kind").lower().startswith("promise") else "check-in"
        rest = rest[k.end():].strip()
    title, _, note = rest.partition(NOTE_SEP)
    return kind, day, start, end, title.strip(), note.strip()


def _task_ids(texts: list[str]) -> list[str]:
    """Ids from the tasks' text: identical tasks get -2, -3… in the order they appear."""
    seen: Counter[str] = Counter()
    ids = []
    for text in texts:
        digest = hashlib.sha1(" ".join(text.split()).casefold().encode("utf-8")).hexdigest()[:10]
        seen[digest] += 1
        ids.append(digest if seen[digest] == 1 else f"{digest}-{seen[digest]}")
    return ids


def parse_follow_ups(markdown: str) -> list[FollowUp]:
    """Every task in follow-ups.md, in file order."""
    lines = (markdown or "").splitlines()
    found: list[tuple[int, bool, str]] = []
    for i, line in enumerate(lines):
        m = _TASK_RE.match(line)
        if m:
            found.append((i, m.group("mark") != " ", m.group("text")))
    items = []
    for (i, done, text), item_id in zip(found, _task_ids([t for _, _, t in found])):
        kind, day, start, end, title, note = parse_task(text)
        items.append(FollowUp(id=item_id, kind=kind, title=title or text, date=day, start=start, end=end,
                              note=note, done=done, line=i + 1))
    return items


def sort_follow_ups(items: list[FollowUp]) -> list[FollowUp]:
    """Open ones first, soonest due first; then done ones, latest first."""
    open_items = sorted((f for f in items if f.open), key=lambda f: (*f.due_key(), f.line))
    done = sorted((f for f in items if f.done), key=lambda f: (f.date or "", f.start or "", f.line), reverse=True)
    return open_items + done


def task_line(*, kind: str, title: str, day: str, start: str | None = None, end: str | None = None,
              note: str = "", done: bool = False) -> str:
    """The Markdown task for a new follow-up. Raises FollowUpError when a value can't be written."""
    if kind not in KINDS:
        raise FollowUpError(f"kind must be one of: {', '.join(KINDS)}.")
    # " — " separates the note, so a title keeps its dashes as "–".
    title = _clean(title).replace("—", "–")
    if not title:
        raise FollowUpError("Say what the follow-up is.")
    if len(title) > MAX_TITLE:
        raise FollowUpError(f"Keep the title under {MAX_TITLE} characters (add the rest as a note).")
    note = _clean(note)
    if len(note) > MAX_NOTE:
        raise FollowUpError(f"Keep the note under {MAX_NOTE} characters.")
    when = _date_or_none(str(day or ""))
    if not when:
        raise FollowUpError(f"{day!r} is not a date (YYYY-MM-DD).")
    start, end = clean_time(start), clean_time(end)
    if end and not start:
        raise FollowUpError("An end time needs a start time.")
    if start and end and end <= start:
        raise FollowUpError("The end time must be after the start time.")
    when += (f" {start}" if start else "") + (f"–{end}" if end else "")
    text = f"{when} · {KIND_LABELS[kind]}: {title}" + (f"{NOTE_SEP}{note}" if note else "")
    return f"- [{'x' if done else ' '}] {text}"


def new_file(name: str) -> str:
    return f"# Follow-ups with {_clean(name) or 'them'}\n"


def add_task(markdown: str, line: str) -> str:
    """Add a task after the last one, or at the end of the file when there are none yet."""
    lines = (markdown or "").splitlines()
    last = max((i for i, text in enumerate(lines) if _TASK_RE.match(text)), default=None)
    if last is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", line] if lines else [line]
    else:
        lines.insert(last + 1, line)
    return "\n".join(lines) + "\n"


def set_done(markdown: str, item: FollowUp, done: bool) -> str:
    """Tick or untick one task, leaving the rest of its line as it was written."""
    lines = (markdown or "").splitlines()
    lines[item.line - 1] = _MARK_RE.sub("[x]" if done else "[ ]", lines[item.line - 1], count=1)
    return "\n".join(lines) + "\n"


def remove_task(markdown: str, item: FollowUp) -> str:
    lines = (markdown or "").splitlines()
    del lines[item.line - 1]
    return "\n".join(lines) + "\n"
