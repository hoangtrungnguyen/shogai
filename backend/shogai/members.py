"""Members: who is part of an organization.

Each organization's people are a Markdown list next to its profile, ``orgs/<id>/members.md``::

    # People at Harbor Labs

    - [[people/an-pham|An Phạm]] — Designer
    - Jonas Weil — recruiter, until 2025

One line per person: a [[link]] to someone in your circle, or just the name of someone who isn't in it, and after
" — " what they do there. The file is the user's too: edit it in any editor. Changing one person rewrites only their
line; the other lines (the heading, notes) are kept as they are. No AI model rewrites this file.

This module only reads and writes the text; the Store does the file I/O.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

MEMBERS_FILE = "members.md"
MAX_MEMBERS = 500
MAX_MEMBER_NAME = 120
MAX_ROLE = 200
ROLE_SEP = " — "

_ITEM_RE = re.compile(r"^[-*+]\s+(?P<text>\S.*?)\s*$")
_LINK_RE = re.compile(r"^\[\[(?P<target>[^\[\]|]+)(?:\|(?P<label>[^\[\]]*))?\]\]")
_ROLE_RE = re.compile(r"\s+[—–-]\s+|\s*:\s+")


class MemberError(ValueError):
    """A member that can't be written (the API answers 422)."""


@dataclass
class Member:
    name: str
    person: str | None = None  # whom the line links to: their id, or their name in a link written by hand
    role: str = ""
    lines: list[str] = field(default_factory=list, compare=False)  # as written, with what is indented below it

    @property
    def id(self) -> str:
        """From who it is, not from their role: changing the role keeps the id."""
        who = f"[[{self.person}]]" if self.person else self.name.casefold()
        return hashlib.sha1(who.encode("utf-8")).hexdigest()[:10]

    @property
    def line(self) -> str:
        who = f"[[people/{self.person}|{self.name}]]" if self.person else self.name
        return f"- {who}{ROLE_SEP + self.role if self.role else ''}"


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def new_member(name: str, person: str | None = None, role: str = "") -> Member:
    """A member to write, tidied. Raises MemberError for what a line can't hold."""
    name = _clean(re.sub(r"[\[\]|]", " ", name))  # brackets and bars belong to the [[link]]
    if not person:  # a plain name ends where " — " or ": " starts a role
        name = _clean(_ROLE_RE.split(name, maxsplit=1)[0])
    role = _clean(role)
    if not name:
        raise MemberError("Who is it? Pick someone, or write a name.")
    if len(name) > MAX_MEMBER_NAME:
        raise MemberError(f"A name can be at most {MAX_MEMBER_NAME} characters long.")
    if len(role) > MAX_ROLE:
        raise MemberError(f"What someone does there can be at most {MAX_ROLE} characters long.")
    member = Member(name, person or None, role)
    member.lines = [member.line]
    return member


def _read(text: str) -> Member:
    """A list item's text: who, then their role."""
    if link := _LINK_RE.match(text):
        target = link["target"].strip().removesuffix("/profile.md").removesuffix("/profile").rpartition("/")[2]
        role = re.sub(r"^\s*(?:[—–:-]\s*)?", "", text[link.end():])
        return Member(_clean(link["label"] or "") or target, target, _clean(role))
    name, *role = _ROLE_RE.split(text, maxsplit=1)
    return Member(_clean(name.strip("*_")), None, _clean(role[0]) if role else "")


def _split(text: str) -> tuple[list[str], list[Member], list[str]]:
    """(the lines before the first person, the people, the lines after the last one)."""
    head: list[str] = []
    members: list[Member] = []
    after: list[str] = []
    for line in text.splitlines():
        if item := _ITEM_RE.match(line):
            if members:  # what stands between two people stays with the first
                members[-1].lines += after
            after = []
            members.append(_read(item["text"]))
            members[-1].lines = [line]
        elif not members:
            head.append(line)
        elif not after and line[:1].isspace() and line.strip():
            members[-1].lines.append(line)
        else:
            after.append(line)
    return head, members, after


def parse_members(text: str) -> list[Member]:
    return _split(text)[1]


def write_members(text: str, org: str, members: list[Member]) -> str:
    """members.md with these people instead of those it lists, each with the lines it came with."""
    head, _, after = _split(text)
    head = head if any(line.strip() for line in head) else [f"# People at {org}", ""]
    return "\n".join([*head, *(line for m in members for line in m.lines), *after]).rstrip() + "\n"
