"""Shared types and Markdown rendering for the four source analyzers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

from ..config import Settings
from ..gemini import GeminiService
from ..observations import CATEGORY_LABELS, observation_line  # noqa: F401 — CATEGORY_LABELS re-exported
from ..prompts import ANALYZER_SYSTEM, ORG_ANALYZER_SYSTEM, SUBJECT_CONTEXT
from ..schemas import (
    AcademicExtraction,
    Analysis,
    FactCheck,
    ImageAnalysis,
    MediaAnalysis,
    Observation,
    SourceAnalysis,
    for_org,
)

AnyAnalysis = TypeVar("AnyAnalysis", bound=SourceAnalysis)

StatusFn = Callable[[str], Awaitable[None]]

VERDICT_LABELS = {
    "supported": "✅ supported",
    "partially_supported": "🟡 partially supported",
    "contested": "⚖️ contested",
    "contradicted": "❌ contradicted",
    "unverifiable": "❔ unverifiable",
}


@dataclass
class Item:
    """One thing to analyze: an uploaded file, a pasted note, or a link."""

    id: str
    kind: str  # image | text | video | audio | academic
    label: str
    note: str = ""
    text: str | None = None
    path: Path | None = None
    mime_type: str | None = None
    url: str | None = None
    original: str | None = None  # original filename
    media: str | None = None  # stored copy, relative to the person folder (e.g. "media/x.jpg")
    recorded: bool = False  # a voice memo the user recorded in the app (the voice is most likely theirs)


@dataclass
class SubjectContext:
    slug: str
    name: str
    relationship: str
    aliases: list[str]
    known: str
    kind: str = "person"  # or "org"

    def system(self, settings: Settings) -> str:
        """The analyzers' system prompt for this kind of subject."""
        prompt = ORG_ANALYZER_SYSTEM if self.kind == "org" else ANALYZER_SYSTEM
        return prompt.format(language=settings.language)

    def schema(self, schema: type[Analysis]) -> type[Analysis]:
        """What the analyzers ask for about this kind of subject."""
        return for_org(schema) if self.kind == "org" else schema

    def render(self, *, local: bool = False) -> str:
        """What the prompt says about the subject. The small local model doesn't get what is already known: it hands
        that back as if the new source said it, which spreads one wrong observation over every later note."""
        known = "(not shown: use only the source below)" if local else self.known.strip()
        to_the_user = "what it is to the user" if self.kind == "org" else "relationship to the user"
        return SUBJECT_CONTEXT.format(
            name=self.name,
            relationship=f" ({to_the_user}: {self.relationship})" if self.relationship else "",
            aliases=f"; also known as {', '.join(self.aliases)}" if self.aliases else "",
            known=known or "(nothing yet — this is a new profile)",
        )


@dataclass
class AnalysisResult:
    item: Item
    analysis: SourceAnalysis
    markdown: str
    model: str
    extra_meta: dict[str, Any] = field(default_factory=dict)
    is_portrait: bool = False
    web_sources: list[dict[str, str]] = field(default_factory=list)


_NOT_A_DATE = {"", "none", "n/a", "na", "null", "unknown", "not specified", "unspecified", "-", "present", "the present",
               "now", "current", "currently", "ongoing", "recent", "recently", "always"}


def local_fixes(analysis: AnyAnalysis, source: str) -> AnyAnalysis:
    """Habits of the small local model, corrected before the note is written. ``source``: all it was given to read.

    - It answered "not about the subject" for 4 of 10 photos that were (TSK-002.8), and for short notes that don't
      repeat the name, and described them anyway; the prompt asks for no observations then. The flag stays only when
      nothing was found: a wrong one puts a warning on the source note, and the advisor skips such notes.
    - It repeats an observation word for word, or observes that "the user is building a profile": its instructions.
    - It dates observations with the example in the instructions ("2024-06"). A year has to be in the source.
    """
    years = {n[-2:] for n in re.findall(r"(?<!\d)(?:\d{4}|\d{2})(?!\d)", source)}
    seen: set[str] = set()
    observations: list[Observation] = []
    for obs in analysis.observations:
        key = " ".join(re.findall(r"\w+", obs.statement.casefold()))
        if key in seen or "building a profile" in key:
            continue
        seen.add(key)
        when = (obs.when or "").strip().strip("().")
        made_up = when.lower() in _NOT_A_DATE or any(y[-2:] not in years for y in re.findall(r"(?:19|20)\d\d", when))
        observations.append(obs.model_copy(update={"when": None}) if made_up else obs)
    return analysis.model_copy(update={"about_subject": analysis.about_subject or bool(observations),
                                       "observations": observations})


Analyzer = Callable[[GeminiService, Settings, SubjectContext, Item, StatusFn], Awaitable[AnalysisResult]]


def _cell(text: Any) -> str:
    return str(text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _media_embed(item: Item) -> list[str]:
    lines: list[str] = []
    if item.media:
        rel = f"../{item.media}"
        if item.kind == "image":
            lines.append(f"![{_cell(item.original or item.label)}]({rel})")
        else:
            lines.append(f"📎 Original file: [{_cell(item.original or item.label)}]({rel})")
    if item.url:
        lines.append(f"🔗 <{item.url}>")
    return lines


def render_source_markdown(
    item: Item,
    analysis: SourceAnalysis,
    subject_name: str,
    *,
    fact_check: FactCheck | None = None,
    fact_check_error: str | None = None,
    web: list[dict[str, str]] | None = None,
    details: list[str] | None = None,
) -> str:
    out: list[str] = [f"# {analysis.title}", "", f"**Summary.** {analysis.summary}", ""]
    if item.note:
        out += [f"> **User note:** {item.note}", ""]
    embeds = _media_embed(item)
    if embeds:
        out += embeds + [""]
    if details:
        out += details
    if not analysis.about_subject:
        out += [f"> ⚠️ The AI model judged that this source does not appear to concern {subject_name}.", ""]

    if isinstance(analysis, AcademicExtraction):
        out += ["## Paper", ""]
        out.append(f"- **Title:** {analysis.paper_title}")
        if analysis.authors:
            out.append(f"- **Authors:** {', '.join(analysis.authors)}")
        out.append(f"- **Year / venue:** {analysis.year or 'n/a'} · {analysis.venue or 'n/a'}")
        if analysis.identifier:
            out.append(f"- **Identifier:** {analysis.identifier}")
        role = f" — {analysis.subject_role}" if analysis.subject_role else ""
        out.append(f"- **Relation to {subject_name}:** {analysis.subject_relation.replace('_', ' ')}{role}")
        out.append("")
        if analysis.key_claims:
            out += ["## Key claims", ""]
            for i, claim in enumerate(analysis.key_claims, 1):
                where = f" _({claim.location})_" if claim.location else ""
                out.append(f"{i}. {claim.claim}{where}  \n   ↳ _Relevance:_ {claim.relevance}")
            out.append("")
        out += ["## Methodology", "", analysis.methodology, ""]
        if analysis.credibility_flags:
            out += ["## Credibility flags", ""] + [f"- {flag}" for flag in analysis.credibility_flags] + [""]

    if analysis.observations:
        out += ["## Observations", ""]
        out += [observation_line(obs) for obs in analysis.observations]
        out.append("")

    if isinstance(analysis, ImageAnalysis) and analysis.visible_text:
        out += ["## Visible text", "", analysis.visible_text, ""]

    if isinstance(analysis, MediaAnalysis):
        if analysis.key_moments:
            out += ["## Key moments", ""] + [f"- `{m.timestamp}` — {m.description}" for m in analysis.key_moments] + [""]
        if analysis.quotes:
            out += ["## Quotes", ""] + [f"> “{q}”\n" for q in analysis.quotes]

    # Of an organization, those in it come first (orgs.py offers them as its people).
    for heading, inside in (("## People in it", True), ("## Other people", False)):
        named = [p for p in analysis.people if getattr(p, "member", False) is inside]
        if named:
            out += [heading, ""] + [f"- **{p.name}** — {p.relation_to_subject}" for p in named] + [""]

    if isinstance(analysis, AcademicExtraction):
        out += ["## Fact-check", ""]
        if fact_check is not None:
            out += [f"**Publication status.** {fact_check.publication_status}", ""]
            if fact_check.authorship_check:
                out += [f"**Authorship.** {fact_check.authorship_check}", ""]
            if fact_check.checks:
                out += ["| Claim | Verdict | Evidence |", "|---|---|---|"]
                for check in fact_check.checks:
                    out.append(
                        f"| {_cell(check.claim)} | {VERDICT_LABELS.get(check.verdict, check.verdict)} | {_cell(check.explanation)} |"
                    )
                out.append("")
            out += [f"**Applicability to {subject_name}.** {fact_check.applicability}", ""]
            out += [f"**Overall.** {fact_check.overall}", ""]
        else:
            out += [f"_Fact-check unavailable: {fact_check_error or 'unknown error'}_", ""]

    if analysis.open_questions:
        out += ["## Open questions", ""] + [f"- {q}" for q in analysis.open_questions] + [""]

    if web:
        out += ["## Web sources", ""] + [f"{i}. [{_cell(w['title'])}]({w['uri']})" for i, w in enumerate(web, 1)] + [""]

    return "\n".join(out).strip() + "\n"
