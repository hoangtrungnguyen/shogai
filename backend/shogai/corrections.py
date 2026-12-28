"""Review chat: after a consume, the user tells a Gemini agent what the analysis got wrong and the
agent edits the stored data (profile.md and the source notes). Every edit is recorded as a change that
the user can undo until something else touches the same file."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, AsyncIterator

from google.genai import types

from . import local_llm
from .advisor import tool_chat
from .config import Settings
from .gemini import GeminiService
from .observations import ObservationItem, section_bounds, replace_observations
from .prompts import CORRECTION_SYSTEM
from .store import (
    SOURCE_LOG_HEADING,
    InvalidValue,
    NotFound,
    Person,
    Store,
    StoreError,
    split_frontmatter,
    strip_source_log,
)

MAX_CHANGES = 500
MAX_REVIEW_SOURCES = 20
MAX_SOURCE_CHARS = 8000
SNIPPET_CHARS = 600
MAX_ROUNDS = 20  # one fix often takes several reads and edits

_SOURCE_ARG = {"type": "string", "description": "Source id such as 's3'."}
_OLD = {"type": "string", "description": "Exact text to replace, copied from the current file; must occur once."}
_NEW = {"type": "string", "description": "The replacement text (empty to delete old_text)."}

TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="read_profile",
        description="Read the current profile.md (frontmatter and body).",
    ),
    types.FunctionDeclaration(
        name="read_source",
        description="Read one source note in full (frontmatter and analysis).",
        parameters_json_schema={"type": "object", "properties": {"source_id": _SOURCE_ARG}, "required": ["source_id"]},
    ),
    types.FunctionDeclaration(
        name="replace_in_profile",
        description="Replace one exact passage of profile.md (frontmatter or body; not the Source Log).",
        parameters_json_schema={
            "type": "object",
            "properties": {"old_text": _OLD, "new_text": _NEW},
            "required": ["old_text", "new_text"],
        },
    ),
    types.FunctionDeclaration(
        name="replace_in_source",
        description="Replace one exact passage of a source note (frontmatter or analysis; the id must stay).",
        parameters_json_schema={
            "type": "object",
            "properties": {"source_id": _SOURCE_ARG, "old_text": _OLD, "new_text": _NEW},
            "required": ["source_id", "old_text", "new_text"],
        },
    ),
    types.FunctionDeclaration(
        name="record_user_note",
        description=(
            "Save something the user told you in this chat as a new source note (kind text), so the profile can "
            "cite it and a rebuild keeps it. Returns the new source id."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short title, e.g. 'Correction: birthday'."},
                "text": {"type": "string", "description": "What the user said, faithfully, in their language."},
            },
            "required": ["title", "text"],
        },
    ),
    types.FunctionDeclaration(
        name="remove_source",
        description="Move a source note to the trash (only when the user wants it dropped).",
        parameters_json_schema={"type": "object", "properties": {"source_id": _SOURCE_ARG}, "required": ["source_id"]},
    ),
]


class ConflictError(StoreError):
    """The file changed after this edit; undo the later change first."""


@dataclass
class Change:
    id: str
    slug: str
    kind: str  # profile | source | note | remove
    label: str
    source_id: str | None = None
    old: str = ""  # the replaced passage (profile / source edits), shown as a diff
    new: str = ""
    before: str = ""  # the whole file before and after, to undo
    after: str = ""
    path: Path | None = None  # the trashed file (remove)
    filename: str = ""
    undone: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_event(self) -> dict[str, Any]:
        return {
            "type": "change",
            "change": {
                "id": self.id,
                "kind": self.kind,
                "label": self.label,
                "source_id": self.source_id,
                "old": _clip(self.old),
                "new": _clip(self.new),
                "undone": self.undone,
            },
        }


def _clip(text: str) -> str:
    return text if len(text) <= SNIPPET_CHARS else text[: SNIPPET_CHARS - 1] + "…"


_MARKS = "*`"  # Markdown emphasis and code marks a model may leave out when it copies a passage


def _plain(text: str) -> tuple[str, list[int]]:
    """The text without emphasis/code marks and with each run of whitespace as one space, and for every
    character kept, where it is in the original."""
    out: list[str] = []
    where: list[int] = []
    for i, ch in enumerate(text):
        if ch in _MARKS:
            continue
        if ch.isspace():
            if out and out[-1] == " ":
                continue
            ch = " "
        out.append(ch)
        where.append(i)
    return "".join(out), where


def _loose_replace(text: str, old: str, new: str, where: str) -> str | None:
    """Replace ``old`` when it matches once only after leaving out ``*``/`` ` `` marks and extra whitespace (the local
    model copies "Role / Occupation: PM" from "**Role / Occupation:** PM"). Only the part that changes is rewritten,
    so the marks around it stay: "**Role / Occupation:** CTO". None when it doesn't match that way either."""
    plain, at = _plain(text)
    plain_old, _ = _plain(old.strip())
    plain_new, _ = _plain(new.strip())
    if not plain_old.strip():
        return None
    count = plain.count(plain_old)
    if count == 0:
        return None
    if count > 1:
        raise InvalidValue(f"old_text occurs {count} times in {where}; include more surrounding text.")
    if plain_old == plain_new:
        raise InvalidValue("old_text and new_text differ only in * or ` marks or spacing; copy the passage "
                           "exactly as the file has it, marks included.")
    # Rewrite only what differs: the common start and end keep their original characters and marks.
    head = 0
    while head < min(len(plain_old), len(plain_new)) and plain_old[head] == plain_new[head]:
        head += 1
    tail = 0
    while (tail < min(len(plain_old), len(plain_new)) - head
           and plain_old[-1 - tail] == plain_new[-1 - tail]):
        tail += 1
    start = plain.index(plain_old)
    first, last = start + head, start + len(plain_old) - tail  # the changed part of `plain`: [first, last)
    middle_new = plain_new[head: len(plain_new) - tail]
    if first == last:  # pure insertion: put it right after the common start
        cut = at[first - 1] + 1 if first > 0 else at[0]
        return text[:cut] + middle_new + text[cut:]
    begin, end = at[first], at[last - 1] + 1
    for mark in ("**", "*", "`"):
        if text[begin:end].count(mark) % 2:
            raise InvalidValue(f"old_text was not found exactly in {where}. Read it again and copy the passage "
                               "exactly, with its ** and ` marks.")
    return text[:begin] + middle_new + text[end:]


def replace_once(text: str, old: str, new: str, where: str) -> str:
    if not old:
        raise InvalidValue("old_text is empty: copy the exact passage to replace.")
    if old == new:
        raise InvalidValue("old_text and new_text are the same; nothing to change.")
    count = text.count(old)
    if count == 0:
        loose = _loose_replace(text, old, new, where)
        if loose is not None:
            return loose
        raise InvalidValue(f"old_text was not found in {where}. Read it again and copy the passage exactly.")
    if count > 1:
        raise InvalidValue(f"old_text occurs {count} times in {where}; include more surrounding text.")
    return text.replace(old, new, 1)


def _profile_key(raw: str) -> tuple[Any, str]:
    """A profile.md without what the app rewrites on its own (timestamps, source count, Source Log)."""
    meta, body = split_frontmatter(raw)
    meta = {k: v for k, v in meta.items() if k not in {"updated", "sources"}}
    return sorted(meta.items(), key=lambda kv: kv[0]), strip_source_log(body).strip()


def _observation_text(markdown: str) -> str:
    """The observations section without the "corrected on" stamp, to compare and to show as a diff."""
    bounds = section_bounds(markdown)
    if not bounds:
        return ""
    lines = markdown[bounds[0] : bounds[2]].splitlines()
    return "\n".join(line for line in lines if not line.startswith("_Corrected by the user on ")).strip()


class Corrector:
    def __init__(self, store: Store, gem: GeminiService, settings: Settings):
        self.store = store
        self.gem = gem
        self.settings = settings
        self._changes: OrderedDict[str, Change] = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ prompt
    def system_prompt(self, slug: str, source_ids: list[str]) -> str:
        person = self.store.get(slug)
        records = self.store.list_sources(slug)
        wanted = {s.strip().lower() for s in source_ids[:MAX_REVIEW_SOURCES]}
        blocks, others = [], []
        for record in records:
            if record.id in wanted:
                _, text = self.store.get_source(slug, record.id)
                if len(text) > MAX_SOURCE_CHARS:
                    text = text[:MAX_SOURCE_CHARS] + "\n…(truncated: call read_source for the rest)"
                blocks.append(f"=== SOURCE {record.id} ({record.kind}) ===\n{text.strip()}\n=== END {record.id} ===")
            else:
                others.append(f"{record.id} {record.title}")
        return CORRECTION_SYSTEM.format(
            kind=self.store.noun.upper(),
            name=person.name,
            slug=slug,
            relationship=f" — {person.relationship}" if person.relationship else "",
            today=date.today().isoformat(),
            sources="\n\n".join(blocks) or "(none given — the user may point at any source)",
            other_sources="; ".join(others) or "(none)",
            profile=self._profile_text(person),
        )

    def _profile_text(self, person: Person) -> str:
        raw = self.store.profile_path(person.slug).read_text(encoding="utf-8")
        head, sep, _ = raw.partition(SOURCE_LOG_HEADING)
        return (head.rstrip() + "\n\n" + SOURCE_LOG_HEADING + "\n(generated — not shown)") if sep else raw

    # ------------------------------------------------------------------- tools
    def label(self, name: str, args: dict[str, Any]) -> str:
        sid = args.get("source_id", "?")
        return {
            "read_profile": "Reading the profile",
            "read_source": f"Reading source {sid}",
            "replace_in_profile": "Editing the profile",
            "replace_in_source": f"Editing source {sid}",
            "record_user_note": "Saving your note as a source",
            "remove_source": f"Removing source {sid}",
        }.get(name, f"Using {name}")

    def execute(self, slug: str, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        try:
            with self.store.lock(slug):
                return self._execute(slug, name, args)
        except StoreError as exc:
            return {"error": str(exc)}, []

    def _execute(self, slug: str, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        sid = str(args.get("source_id", ""))
        if name == "read_profile":
            return {"profile": self._profile_text(self.store.get(slug))}, []
        if name == "read_source":
            record, text = self.store.get_source(slug, sid)
            return {"source_id": record.id, "markdown": text}, []
        if name == "replace_in_profile":
            return self._replace_profile(slug, str(args.get("old_text", "")), str(args.get("new_text", "")))
        if name == "replace_in_source":
            return self._replace_source(slug, sid, str(args.get("old_text", "")), str(args.get("new_text", "")))
        if name == "record_user_note":
            return self._record_note(slug, str(args.get("title", "")), str(args.get("text", "")))
        if name == "remove_source":
            return self._remove_source(slug, sid)
        return {"error": f"Unknown tool {name!r}."}, []

    def _replace_profile(self, slug: str, old: str, new: str):
        path = self.store.profile_path(slug)
        before = path.read_text(encoding="utf-8")
        log_at = before.find(SOURCE_LOG_HEADING)
        if log_at >= 0 and old and old in before[log_at:] and old not in before[:log_at]:
            raise InvalidValue("The Source Log is generated by the app and cannot be edited.")
        editable = before[:log_at] if log_at >= 0 else before
        edited = replace_once(editable, old, new, "profile.md") + (before[log_at:] if log_at >= 0 else "")
        self.store.write_raw(slug, edited)
        after = path.read_text(encoding="utf-8")
        change = self._record(Change(id="", slug=slug, kind="profile", label="Edited the profile",
                                     old=old, new=new, before=before, after=after))
        return {"ok": True, "change_id": change.id}, [change.to_event()]

    def _replace_source(self, slug: str, sid: str, old: str, new: str):
        record, before = self.store.get_source(slug, sid)
        edited = replace_once(before, old, new, record.id)
        self.store.write_source(slug, record.id, edited)
        after = self.store.source_path(slug, record.id).read_text(encoding="utf-8")
        change = self._record(Change(id="", slug=slug, kind="source", label=f"Edited source {record.id}",
                                     source_id=record.id, old=old, new=new, before=before, after=after))
        return {"ok": True, "change_id": change.id}, [change.to_event()]

    def _record_note(self, slug: str, title: str, text: str):
        text, title = text.strip(), title.strip() or "Correction from the review chat"
        if not text:
            raise InvalidValue("The note is empty.")
        day = date.today().isoformat()
        markdown = f"# {title}\n\n**Summary.** {text}\n\n> **User note:** told in the review chat on {day}.\n\n{text}\n"
        record = self.store.add_source(slug, kind="text", title=title, summary=text[:300], markdown=markdown,
                                       note="Review chat correction")
        self.store.save_profile(slug, backup=False, touch=False)  # list it in the Source Log
        change = self._record(Change(id="", slug=slug, kind="note", label=f"Saved your note as {record.id}",
                                     source_id=record.id, new=text, filename=record.filename))
        return {"ok": True, "source_id": record.id, "change_id": change.id}, [change.to_event()]

    def _remove_source(self, slug: str, sid: str):
        record, _ = self.store.get_source(slug, sid)
        trashed = self.store.trash_source(slug, record.id)
        change = self._record(Change(id="", slug=slug, kind="remove", label=f"Removed source {record.id}",
                                     source_id=record.id, old=record.title, path=trashed, filename=record.filename))
        return {"ok": True, "removed": record.id, "change_id": change.id}, [change.to_event()]

    def set_observations(self, slug: str, sid: str, observations: list[ObservationItem]) -> Change | None:
        """The user's own correction of a source's observations (made in the app, not by the agent): undoable
        like the agent's edits. None when nothing changed."""
        with self.store.lock(slug):
            record, before = self.store.get_source(slug, sid)
            edited = replace_observations(before, observations)
            if _observation_text(edited) == _observation_text(before):
                return None
            self.store.write_source(slug, record.id, edited)
            after = self.store.source_path(slug, record.id).read_text(encoding="utf-8")
        return self._record(Change(id="", slug=slug, kind="source", label=f"Corrected the observations of {record.id}",
                                   source_id=record.id, old=_observation_text(before), new=_observation_text(after),
                                   before=before, after=after))

    def _record(self, change: Change) -> Change:
        with self._lock:
            change.id = uuid.uuid4().hex[:12]
            self._changes[change.id] = change
            while len(self._changes) > MAX_CHANGES:
                self._changes.popitem(last=False)
        return change

    # -------------------------------------------------------------------- undo
    def knows(self, change_id: str) -> bool:
        return change_id in self._changes

    def undo(self, change_id: str) -> Change:
        change = self._changes.get(change_id)
        if change is None:
            raise NotFound("This change is no longer known (the server restarted?); edit the file by hand instead.")
        if change.undone:
            return change
        slug = change.slug
        with self.store.lock(slug):
            if change.kind == "profile":
                current = self.store.profile_path(slug).read_text(encoding="utf-8")
                if _profile_key(current) != _profile_key(change.after):
                    raise ConflictError("The profile changed after this edit. Undo the later changes first.")
                self.store.write_raw(slug, change.before)
            elif change.kind == "source":
                path = self.store.source_path(slug, change.source_id or "")
                if path.read_text(encoding="utf-8") != change.after:
                    raise ConflictError(f"{change.source_id} changed after this edit. Undo the later changes first.")
                self.store.write_source(slug, change.source_id or "", change.before)
            elif change.kind == "note":
                self.store.trash_source(slug, change.source_id or "")
            elif change.kind == "remove":
                assert change.path is not None
                self.store.restore_source(slug, change.path, change.filename)
            change.undone = True
        return change

    # -------------------------------------------------------------------- chat
    async def chat(self, slug: str, messages: list[dict[str, str]], sources: list[str]) -> AsyncIterator[dict[str, Any]]:
        self.store.get(slug)  # 404 before streaming
        if self.settings.uses_local("review"):
            async for event in local_llm.tool_chat(
                self.settings,
                task="review",
                system=self.system_prompt(slug, sources),
                declarations=TOOL_DECLARATIONS,
                messages=messages,
                execute=lambda name, args: self.execute(slug, name, args),
                label=self.label,
                max_rounds=MAX_ROUNDS,
            ):
                yield event
            return
        async for event in tool_chat(
            self.gem,
            model=self.settings.model_advisor,
            thinking=self.settings.advisor_thinking,
            task="review",
            system=self.system_prompt(slug, sources),
            declarations=TOOL_DECLARATIONS,
            messages=messages,
            execute=lambda name, args: self.execute(slug, name, args),
            label=self.label,
            max_rounds=MAX_ROUNDS,
        ):
            yield event
