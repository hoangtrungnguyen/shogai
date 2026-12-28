"""The "## Observations" section of a source note, as data: read it back into Observation objects and
write an edited list in its place. Lets the user correct what the AI model observed, by hand."""

from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel, Field, field_validator

from .schemas import Certainty

CATEGORY_LABELS = {
    "identity": "Identity",
    "personality": "Personality",
    "communication": "Communication",
    "interests": "Interests",
    "preferences": "Preferences",
    "values": "Values",
    "work_education": "Work & education",
    "relationships": "Relationships",
    "life_events": "Life events",
    "appearance": "Appearance",
    "health_wellbeing": "Health & wellbeing",
    "relationship_with_user": "Our relationship",
    "other": "Other",
    # Of an organization, beside identity, relationship_with_user and other (schemas.OrgCategory).
    "products_services": "Products & services",
    "people_roles": "People & roles",
    "culture": "Culture",
    "milestones": "Milestones & news",
    "contact": "Contact & places",
}
_CATEGORY_BY_LABEL = {label.lower(): key for key, label in CATEGORY_LABELS.items()}
CERTAINTIES = ("confirmed", "likely", "uncertain")

HEADING = "## Observations"
CORRECTED_PREFIX = "_Corrected by the user on "
# Sections render_source_markdown writes after the observations: a new section goes before the first of them.
_LATER_HEADINGS = (
    "## Visible text", "## Key moments", "## Quotes", "## People in it", "## Other people", "## Fact-check",
    "## Open questions", "## Web sources",
)

_HEADING_RE = re.compile(r"^##[ \t]+Observations[ \t]*$", re.M)
_NEXT_HEADING_RE = re.compile(r"^#{1,2}[ \t]+\S", re.M)
_ITEM_RE = re.compile(
    r"^- \*\*(?P<label>[^*]+)\*\*\s*·\s*(?P<certainty>\w+)\s*—\s*(?P<rest>.*?)"
    r"(?:\s*\n\s*_Evidence:_[ \t]*(?P<evidence>.*))?\s*$",
    re.S,
)
_WHEN_RE = re.compile(r"\s*_\(when: (?P<when>[^)]*)\)_\s*$")
_LOCK = "🔒"
_APP_ITEM_RE = re.compile(r"^- \*\*[^*]+\*\*\s*·\s*\w+\s*—")


class ObservationItem(BaseModel):
    """An observation as the user edits it. Like schemas.Observation, but the category may also be a label
    the model made up (e.g. 'Lifestyle'), kept as written."""

    category: str = Field(default="other", max_length=60)
    statement: str = Field(max_length=2000)
    evidence: str = Field(default="", max_length=2000)
    certainty: Certainty = "likely"
    when: str | None = Field(default=None, max_length=80)
    sensitive: bool = False

    @field_validator("statement")
    @classmethod
    def _statement_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("An observation needs a statement.")
        return value

    @field_validator("category")
    @classmethod
    def _clean_category(cls, value: str) -> str:
        return " ".join(value.replace("*", "").split()) or "other"


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


def observation_line(obs: ObservationItem | object) -> str:
    """One observation as render_source_markdown writes it (two lines: the statement, then its evidence)."""
    label = CATEGORY_LABELS.get(obs.category, obs.category)
    when = f" _(when: {_one_line(obs.when)})_" if _one_line(obs.when) else ""
    lock = f" {_LOCK}" if obs.sensitive else ""
    return (
        f"- **{label}** · {obs.certainty} — {_one_line(obs.statement)}{when}{lock}  \n"
        f"  _Evidence:_ {_one_line(obs.evidence)}"
    )


def section_bounds(markdown: str) -> tuple[int, int, int] | None:
    """(start of the heading, start of the items, end of the section) or None when there is no section."""
    match = _HEADING_RE.search(markdown)
    if not match:
        return None
    nxt = _NEXT_HEADING_RE.search(markdown, match.end())
    return match.start(), match.end(), nxt.start() if nxt else len(markdown)


def _parse_item(text: str) -> ObservationItem:
    match = _ITEM_RE.match(text.strip())
    if not match:  # not in the app's format (edited by hand?): keep its words
        return ObservationItem(statement=_one_line(text.lstrip("-* ")) or "?")
    rest = match["rest"].strip()
    sensitive = rest.endswith(_LOCK)
    if sensitive:
        rest = rest[: -len(_LOCK)].rstrip()
    when = None
    when_match = _WHEN_RE.search(rest)
    if when_match:
        when, rest = when_match["when"].strip() or None, rest[: when_match.start()]
    label = match["label"].strip()
    certainty = match["certainty"].lower()
    return ObservationItem(
        category=_CATEGORY_BY_LABEL.get(label.lower(), label),
        statement=_one_line(rest) or "?",
        evidence=_one_line(match["evidence"]),
        certainty=certainty if certainty in CERTAINTIES else "likely",
        when=when,
        sensitive=sensitive,
    )


def parse_observations(markdown: str) -> list[ObservationItem]:
    bounds = section_bounds(markdown)
    if not bounds:
        return []
    items: list[list[str]] = []
    for line in markdown[bounds[1] : bounds[2]].splitlines():
        # Only the app's own bullets start an observation: evidence may quote a note's bullet list.
        if _APP_ITEM_RE.match(line) or (not items and re.match(r"^[-*] ", line)):
            items.append([line])
        elif items and line.strip() and not line.startswith(CORRECTED_PREFIX):
            items[-1].append(line)
    return [_parse_item("\n".join(lines)) for lines in items]


def corrected_on(markdown: str) -> str | None:
    """The date the user last corrected the observations, if they did."""
    bounds = section_bounds(markdown)
    if not bounds:
        return None
    match = re.search(re.escape(CORRECTED_PREFIX) + r"(\d{4}-\d{2}-\d{2})", markdown[bounds[1] : bounds[2]])
    return match[1] if match else None


def render_section(observations: list[ObservationItem], *, corrected: str | None = None) -> str:
    """The whole section, ending in a blank line; empty when there is nothing to say."""
    if not observations:
        return ""
    lines = [HEADING, "", *(observation_line(o) for o in observations), ""]
    if corrected:
        lines += [f"{CORRECTED_PREFIX}{corrected}._", ""]
    return "\n".join(lines) + "\n"


def replace_observations(markdown: str, observations: list[ObservationItem], *, today: str | None = None) -> str:
    """The note with its Observations section replaced (added, or removed when the list is empty)."""
    section = render_section(observations, corrected=today or date.today().isoformat())
    bounds = section_bounds(markdown)
    if bounds:
        start, end = bounds[0], bounds[2]
    else:
        at = [markdown.find("\n" + h + "\n") for h in _LATER_HEADINGS]
        found = [i + 1 for i in at if i >= 0]
        start = end = min(found) if found else len(markdown)
        if not found and section:
            markdown = markdown.rstrip() + "\n\n"
            start = end = len(markdown)
    return (markdown[:start] + section + markdown[end:]).rstrip() + "\n"
