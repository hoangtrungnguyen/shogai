"""Profile merging without an AI model: file the observations of new source notes into the profile, as they are.

Used when profile merging is set to the local model. That model is too small to rewrite a whole profile: on short notes
it repeated itself until its answer was cut off, and otherwise it copied examples from the prompt into the profile as
facts about the person. Everything a profile needs is already in the source notes as observations, each with a category,
so the app puts each one under its heading with its citation. Nothing is rephrased, and nothing can be made up here.

What is in the profile stays as it is, whoever wrote it. The exceptions are bullets that cite only sources the user has
deleted, or whose observations they have corrected since; and only when every source there is gets merged, as on
"Rebuild profile".
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .advisor import UNRELATED_MARK
from .observations import ObservationItem, corrected_on, parse_observations
from .schemas import ProfileUpdate
from .store import CITATION, EMPTY_PROFILE_NOTE, Org, Person, SourceRecord, cited_ids, split_references

# The sections of a profile, in order (the structure in prompts.SYNTHESIS_SYSTEM, plus two for what fits none of them).
SECTIONS = (
    "At a Glance", "Personality & Temperament", "Communication Style", "Interests & Passions", "Likes & Dislikes",
    "Values & Beliefs", "Work, Education & Expertise", "People in Their Life", "Timeline", "Appearance & Style",
    "Health & Wellbeing", "Research & Evidence", "Our Relationship", "Other Notes", "Advisor Notes", "Open Questions",
)
SECTION_OF = {
    "identity": "At a Glance",
    "personality": "Personality & Temperament",
    "communication": "Communication Style",
    "interests": "Interests & Passions",
    "preferences": "Likes & Dislikes",
    "values": "Values & Beliefs",
    "work_education": "Work, Education & Expertise",
    "relationships": "People in Their Life",
    "life_events": "Timeline",
    "appearance": "Appearance & Style",
    "health_wellbeing": "Health & Wellbeing",
    "relationship_with_user": "Our Relationship",
}
OTHER = "Other Notes"

# The same for an organization (the structure in prompts.ORG_SYNTHESIS_SYSTEM).
ORG_SECTIONS = (
    "At a Glance", "What It Does", "People", "Culture & Ways of Working", "Contact & Practical Details", "Timeline",
    "Research & Evidence", "You and {name}", OTHER, "Advisor Notes", "Open Questions",
)
ORG_SECTION_OF = {
    "identity": "At a Glance",
    "products_services": "What It Does",
    "people_roles": "People",
    "culture": "Culture & Ways of Working",
    "contact": "Contact & Practical Details",
    "milestones": "Timeline",
    "relationship_with_user": "You and {name}",
}


class Layout(NamedTuple):
    """The headings of a profile, in order, and the one each category of observation goes under."""

    sections: tuple[str, ...]
    section_of: dict[str, str]


def _layout(subject: Person) -> Layout:
    if not isinstance(subject, Org):
        return Layout(SECTIONS, SECTION_OF)
    return Layout(tuple(s.replace("{name}", subject.name) for s in ORG_SECTIONS),
                  {category: s.replace("{name}", subject.name) for category, s in ORG_SECTION_OF.items()})


_HEADING = re.compile(r"^##[ \t]+(?P<name>\S.*?)[ \t]*#*$")
_BULLET = re.compile(r"^[-*+] ")
_DATED = re.compile(r"^[-*+] \*\*(\d{4}(?:-\d{2}){0,2})")
_FIRST_SENTENCE = re.compile(r"^.{12,}?[.!?…](?=\s|$)", re.S)  # not the "Dr." of "Dr. An teaches…"
_ABOUT_USER = re.compile(r"^the user\b", re.I)
_FIELD = r"^\*\*{}[^*]*\*\*\s*(\S.*)$"  # "**Overall.** …" in the note of a paper
_DETAIL = r"^- \*\*{}:\*\*\s*(\S.*)$"  # "- **Taken:** …" in the note of a photo

Block = list[str]  # a paragraph or a bullet with its continuation lines


def _key(text: str) -> str:
    """A bullet or heading reduced to its words, to see whether two say the same."""
    text = re.sub(r"\((?:likely|uncertain)\)", "", CITATION.sub("", text)).replace("&", " and ")
    return " ".join(re.findall(r"\w+", text.casefold()))


class _Section:
    def __init__(self, heading: str, lines: list[str]):
        self.heading = heading  # the line itself; "" for what comes before the first heading
        self.name = m["name"] if (m := _HEADING.match(heading)) else ""
        self.blocks = _blocks(lines)
        self._text = "\n".join([heading, *lines] if heading else lines).strip()
        self._blocks = [list(b) for b in self.blocks]

    def render(self) -> str:
        if self.blocks == self._blocks:
            return self._text  # untouched: exactly as it was written
        out: list[str] = [self.heading, ""] if self.heading else []
        for before, block in zip([None, *self.blocks], self.blocks):
            if before is not None and not (_BULLET.match(before[0]) and _BULLET.match(block[0])):
                out.append("")
            out += block
        return "\n".join(out).strip()


def _blocks(lines: list[str]) -> list[Block]:
    blocks: list[Block] = []
    gap = True
    fence = False
    for line in lines:
        if fence or line.lstrip().startswith("```"):  # a code block stays in one piece, blank lines included
            if fence or not gap:
                blocks[-1].append(line)
            else:
                blocks.append([line])
            if line.lstrip().startswith("```"):
                fence = not fence
            gap = False
        elif not line.strip():
            gap = True
        elif blocks and not _BULLET.match(line) and (not gap or line[0] in " \t"):
            blocks[-1] += [""] * gap + [line]  # continues the paragraph or bullet above
            gap = False
        else:
            blocks.append([line])
            gap = False
    return blocks


def _split(body: str) -> list[_Section]:
    """The profile as sections; the first one, without a heading, holds the title and the portrait."""
    parts: list[tuple[str, list[str]]] = [("", [])]
    fence = False
    for line in body.splitlines():
        fence ^= line.lstrip().startswith("```")
        if not fence and _HEADING.match(line):
            parts.append((line, []))
        else:
            parts[-1][1].append(line)
    return [_Section(heading, lines) for heading, lines in parts]


def _place(sections: list[_Section], name: str, layout: Layout) -> _Section:
    """The section called ``name``, added where the usual order puts it."""
    for section in sections[1:]:
        if _key(section.name) == _key(name):
            return section
    order = {_key(s): i for i, s in enumerate(layout.sections)}
    mine = order[_key(name)]
    at = next((i for i, s in enumerate(sections) if i and order.get(_key(s.name), -1) > mine), len(sections))
    new = _Section(f"## {name}", [])
    sections.insert(at, new)
    return new


def _bullet(obs: ObservationItem, source: str, layout: Layout) -> tuple[str, str]:
    """(section, bullet) for one observation."""
    section = layout.section_of.get(obs.category, OTHER)
    if _ABOUT_USER.match(obs.statement):  # "The user likes tea" is not something the person likes
        section = layout.section_of["relationship_with_user"]
    statement = obs.statement.strip()
    if obs.when and section == "Timeline":
        statement = f"**{obs.when}** — {statement}"
    elif obs.when and obs.when not in statement:
        statement = f"{statement.rstrip('.')} ({obs.when})"
    if obs.certainty != "confirmed":
        statement += f" ({obs.certainty})"
    return section, f"- {statement} [{source}]"


def _find(pattern: str, name: str, markdown: str) -> str:
    match = re.search(pattern.format(name), markdown, re.M)
    return match[1].strip() if match else ""


def _photo(record: SourceRecord, markdown: str) -> str | None:
    """The Timeline bullet of a photo: when and where it was taken, from the file itself."""
    taken = _find(_DETAIL, "Taken", markdown)
    if not taken:
        return None
    place, _, link = _find(_DETAIL, "Place", markdown).partition(" · [map]")
    extra = ", ".join(x for x in (f"[map]{link}" if link else "", _find(_DETAIL, "Device", markdown)) if x)
    where = f" · {place}" if place else ""
    return (f"- **{taken.split(' (')[0]}**{where} — {record.title.strip().rstrip('.')} [{record.id}]"
            + (f" ({extra})" if extra else ""))


def _paper(record: SourceRecord, markdown: str) -> str:
    """The Research & Evidence bullet of a paper: what it is, what the fact-check found, and how far it applies."""
    said = [record.summary.strip(), _find(_FIELD, "Overall", markdown), _find(_FIELD, "Applicability", markdown)]
    return f"- **{record.title.strip().rstrip('.')}** — {' '.join(' '.join(s.split()) for s in said if s)} [{record.id}]"


def _bullets(record: SourceRecord, markdown: str, layout: Layout) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if record.kind == "academic":
        out.append(("Research & Evidence", _paper(record, markdown)))
    if photo := _photo(record, markdown):
        out.append(("Timeline", photo))
    for obs in parse_observations(markdown):
        if obs.sensitive and obs.certainty != "confirmed":
            continue  # health, religion, money…: only what a source states, never a guess
        out.append(_bullet(obs, record.id, layout))
    return out


def _add(sections: list[_Section], name: str, bullet: str, source: str, layout: Layout) -> bool:
    """File one bullet. A profile that already says the same gets the citation only. Whether anything changed."""
    for section in sections[1:]:
        for block in section.blocks:
            if _BULLET.match(block[0]) and _key(" ".join(block)) == _key(bullet):
                text = "\n".join(block)
                if source in cited_ids(text):
                    return False
                cites = list(CITATION.finditer(text))
                text = (text[: cites[-1].end() - 1] + f", {source}" + text[cites[-1].end() - 1:] if cites
                        else f"{text} [{source}]")
                block[:] = text.split("\n")
                return True
    blocks = _place(sections, name, layout).blocks
    at = len(blocks)
    if date := _DATED.match(bullet):  # the Timeline is in order of time
        at = next((i for i, b in enumerate(blocks) if (d := _DATED.match(b[0])) and d[1] > date[1]), at)
    blocks.insert(at, [bullet])
    return True


def _drop(sections: list[_Section], stale: set[str]) -> int:
    """Take out the bullets, and the portrait, that rest on nothing but these sources. How many."""
    dropped = 0
    for section in list(sections):
        kept = []
        for block in section.blocks:
            ids = cited_ids("\n".join(block))
            if ids and ids <= stale and (_BULLET.match(block[0]) or block[0].startswith(">")):
                dropped += 1
            else:
                kept.append(block)
        if section.blocks and not kept and section.heading:
            sections.remove(section)
        section.blocks = kept
    return dropped


def _portrait(summary: str) -> str:
    """The first sentence of a source's summary: who this person is, in one line."""
    text = " ".join(summary.split())
    first = _FIRST_SENTENCE.match(text)
    return first.group() if first else text


def file_sources(person: Person, sources: list[tuple[SourceRecord, str]]) -> ProfileUpdate:
    """The profile with the observations of ``sources`` filed in it.

    A source the profile already cites was merged before, by this function or by Gemini in its own words, so it is left
    alone, unless the user has corrected its observations since: then these replace what the profile had from it.
    """
    body, _ = split_references(person.body)
    layout = _layout(person)
    sections = _split(body)
    head = sections[0]
    written = [b for b in head.blocks if not b[0].startswith(EMPTY_PROFILE_NOTE)]
    empty = len(written) < len(head.blocks)  # a new profile: only the app's "nothing recorded yet"
    head.blocks = written
    given = {record.id for record, _ in sources}
    in_profile = cited_ids(body)

    rebuild = bool(sources) and len(sources) == person.source_count  # every source there is
    deleted = in_profile - given if rebuild else set()
    corrected = {r.id for r, markdown in sources if r.id in in_profile and corrected_on(markdown)}
    dropped = _drop(sections, deleted | corrected)

    changes: list[str] = []
    if dropped:
        why = " or ".join(w for w, ids in (("deleted", deleted), ("corrected", corrected)) if ids)
        changes.append(f"Took out {dropped} line{'s' * (dropped != 1)} that came from notes you {why}")
    filed: list[SourceRecord] = []
    for record, markdown in sources:
        if record.id in in_profile and record.id not in corrected:
            continue
        names = [name for name, bullet in _bullets(record, markdown, layout)
                 if _add(sections, name, bullet, record.id, layout)]
        if names:
            filed.append(record)
            changes.append(f"Filed {len(names)} observation{'s' * (len(names) != 1)} from “{record.title}” "
                           f"[{record.id}] under {'; '.join(dict.fromkeys(names))}")
        else:
            changes.append(f"“{record.title}” [{record.id}] has nothing new to file")

    # The portrait under the title, for a profile without one: what the first useful source says in a sentence.
    summary = person.summary
    about = [r for r, markdown in sources if r.summary.strip() and (r in filed or UNRELATED_MARK not in markdown)]
    if about and (empty or dropped) and not any(b[0].startswith(">") for b in head.blocks):
        source = next((r for r in about if r in filed), about[0])
        summary = _portrait(source.summary)
        head.blocks.insert(bool(head.blocks) and head.blocks[0][0].startswith("# "), [f"> {summary} [{source.id}]"])
    if empty and not filed and not about:
        body_now = body  # still nothing to say about them
    else:
        body_now = "\n\n".join(text for section in sections if (text := section.render()))
    if not changes or body_now.strip() == body.strip():
        changes = ["Nothing new: the profile already has every source"]
    return ProfileUpdate(summary=summary, profile_markdown=body_now, changes=changes)
