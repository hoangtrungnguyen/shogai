"""Green flags: one reading of everything the user knows about a person — is this someone good to have close?

It reads the profile, every source note (newest first, as many as fit), the user's intention and follow-ups, and
asks the "flags" job's model for a FlagReport: a verdict with green flags and watch-outs, the person's
characteristics, likely future behaviour and what the user could do next. The report is saved as
people/<slug>/green-flags.md (Markdown that cites its notes like [s3]); the previous one goes to history/.

The file is the app's opinion, not a note: search, the profile merge and the public page never read it."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from . import local_llm
from .advisor import UNRELATED_MARK, local_profile
from .config import Settings
from .gemini import GeminiService
from .prompts import FLAGS_SYSTEM, FLAGS_TASK
from .schemas import Flag, FlagReport
from .store import (HISTORY_DIR, HISTORY_KEEP, Person, Store, atomic_write, join_frontmatter, now_iso,
                    split_frontmatter, split_references)

FLAGS_FILE = "green-flags.md"
JOB = "flags"
# How much of the notes goes to the model. Gemini's context is huge; this keeps a call quick and cheap.
GEMINI_BUDGET_CHARS = 400_000
# The local model: this share of its context for the notes (the schema and the answer need the rest).
LOCAL_SHARE = 0.45
CHARS_PER_TOKEN = 2.8
MIN_SOURCE_CHARS = 400  # a source cut shorter than this is left out instead

VERDICTS: dict[str, str] = {
    "green": "Green flag",
    "mostly_green": "Mostly green",
    "mixed": "Mixed signals",
    "caution": "Proceed with caution",
    "too_early": "Too early to tell",
}
LIKELIHOOD = {"likely": "Likely", "possible": "Possible", "unlikely": "Unlikely"}
_SOURCE_ID = re.compile(r"^\[?\s*s(\d{1,4})\s*\]?$", re.I)


def flags_path(store: Store, slug: str):
    return store.person_dir(slug) / FLAGS_FILE


def _follow_ups_text(person: Person) -> str:
    lines = [f"- [{'x' if f.done else ' '}] {f.describe()}" for f in person.follow_ups[:20]]
    return "\n".join(lines) or "(none)"


def _source_blocks(store: Store, slug: str, budget: int) -> tuple[list[str], int]:
    """The person's source notes, newest first, as many as fit in ``budget`` characters; and how many there are."""
    records = store.list_sources(slug)
    blocks: list[str] = []
    left = budget
    for record in reversed(records):
        try:
            _, text = store.get_source(slug, record.id)
        except OSError:
            continue
        _, body = split_frontmatter(text)
        if UNRELATED_MARK in body:
            continue  # the analysis found the source is not about this person
        head = f"### [{record.id}] {record.kind} — {record.title} ({record.created[:10]})\n"
        block = head + body.strip()
        if len(block) > left:
            if left < MIN_SOURCE_CHARS:
                break
            block = block[:left].rstrip() + "\n…(cut)"
        blocks.append(block)
        left -= len(block) + 2
    return blocks, len(records)


def build_prompt(store: Store, person: Person, settings: Settings, *, local: bool = False) -> tuple[str, str]:
    """The system prompt and the task for one person."""
    system = FLAGS_SYSTEM.format(name=person.name, language=settings.language, today=date.today().isoformat())
    body, _ = split_references(person.body)
    if local:
        budget = int(settings.local_context * LOCAL_SHARE * CHARS_PER_TOKEN)
        profile = local_profile(body, budget // 2)
    else:
        budget = GEMINI_BUDGET_CHARS
        profile = body.strip()
    frame = dict(
        name=person.name,
        relationship=person.relationship or "(not set)",
        intention=person.intention.strip() or "(not written)",
        follow_ups=_follow_ups_text(person),
        profile=profile or "(empty)",
    )
    blocks, total = _source_blocks(store, person.slug, max(0, budget - len(profile)))
    task = FLAGS_TASK.format(**frame, count=len(blocks), total=total, sources="\n\n".join(blocks) or "(none)")
    return system, task


def _ids(sources: list[str], valid: set[str]) -> list[str]:
    out: list[str] = []
    for raw in sources:
        match = _SOURCE_ID.match(str(raw).strip())
        sid = f"s{int(match.group(1))}" if match else ""
        if sid in valid and sid not in out:
            out.append(sid)
    return out


def _cite(sources: list[str], valid: set[str]) -> str:
    ids = _ids(sources, valid)
    return f" [{', '.join(ids)}]" if ids else ""


def _flags(items: list[Flag], valid: set[str]) -> list[str]:
    return [f"- **{f.flag.strip()}** — {f.evidence.strip()}{_cite(f.sources, valid)}" for f in items]


def render(report: FlagReport, person: Person, valid: set[str]) -> str:
    """The report as Markdown, citing only source ids the person has."""
    out = [f"# Green flags · {person.name}", "",
           f"**{VERDICTS[report.verdict]}** · confidence {report.confidence}", "", report.summary.strip()]
    if report.green_flags:
        out += ["", "## Green flags", *_flags(report.green_flags, valid)]
    if report.watch_outs:
        out += ["", "## Watch-outs", *_flags(report.watch_outs, valid)]
    if report.characteristics:
        out += ["", "## Characteristics"]
        out += [f"- **{t.trait.strip()}** — {t.description.strip()}{_cite(t.sources, valid)}" for t in report.characteristics]
    if report.predictions:
        out += ["", "## Likely future behaviour"]
        out += [f"- *{LIKELIHOOD[p.likelihood]}* — {p.behavior.strip()} {p.reasoning.strip()}{_cite(p.sources, valid)}"
                for p in report.predictions]
    if report.actions:
        out += ["", "## What you could do"]
        for i, a in enumerate(report.actions, 1):
            when = f" *({a.when.strip()})*" if a.when and a.when.strip() else ""
            out.append(f"{i}. **{a.action.strip()}**{when} — {a.why.strip()}")
    if report.unknowns:
        out += ["", "## Worth finding out", *[f"- {q.strip()}" for q in report.unknowns if q.strip()]]
    return "\n".join(out).strip() + "\n"


class GreenFlags:
    def __init__(self, store: Store, gem: GeminiService, settings: Settings):
        self.store = store
        self.gem = gem
        self.settings = settings

    def read(self, slug: str) -> dict[str, Any] | None:
        """The saved reading, or None. ``stale``: notes were added or removed since it was made."""
        person = self.store.get(slug)
        path = flags_path(self.store, slug)
        if not path.is_file():
            return None
        meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        verdict = str(meta.get("verdict") or "")
        source_count = meta.get("source_count")
        return {
            "verdict": verdict if verdict in VERDICTS else None,
            "verdict_label": VERDICTS.get(verdict, "Reading"),
            "confidence": meta.get("confidence"),
            "assessed": meta.get("assessed"),
            "model": meta.get("model"),
            "source_count": source_count,
            "stale": isinstance(source_count, int) and source_count != person.source_count,
            "markdown": body,
        }

    async def generate(self, person: Person) -> tuple[FlagReport, str]:
        local = self.settings.uses_local(JOB)
        system, task = build_prompt(self.store, person, self.settings, local=local)
        if local:
            report = await local_llm.structured(self.settings, prompt=task, schema=FlagReport, system=system, task=JOB)
            return report, self.settings.local_model
        report, _ = await self.gem.generate_structured(
            model=self.settings.model_advisor, contents=task, schema=FlagReport, system=system,
            thinking=self.settings.advisor_thinking, task=JOB,
        )
        return report, self.settings.model_advisor

    async def assess(self, slug: str) -> dict[str, Any]:
        person = self.store.get(slug)
        report, model = await self.generate(person)
        valid = {r.id for r in self.store.list_sources(slug)}
        meta = {
            "person": slug,
            "verdict": report.verdict,
            "confidence": report.confidence,
            "assessed": now_iso(),
            "model": model,
            "source_count": person.source_count,
        }
        text = join_frontmatter(meta, render(report, person, valid))
        with self.store.lock(slug):
            path = flags_path(self.store, slug)
            if path.is_file():  # keep earlier readings, to see how they changed
                hdir = self.store.person_dir(slug) / HISTORY_DIR
                hdir.mkdir(parents=True, exist_ok=True)
                atomic_write(hdir / f"green-flags-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.md",
                             path.read_text(encoding="utf-8"))
                for old in sorted(hdir.glob("green-flags-*.md"))[:-HISTORY_KEEP]:
                    old.unlink(missing_ok=True)
            atomic_write(path, text)
        return self.read(slug)  # type: ignore[return-value]
