"""Organizations: the companies, schools and clubs around you, and who is part of them.

An organization is stored like a person, in data/orgs/<id>/ (store.OrgStore): a cited profile, sources, stored
originals, and it consumes sources the same way. What it has besides:

- its people (members.md, see members.py). Someone in your circle is linked to their profile.
- its notes and documents: the resources that belong to it (resources.py), listed on its page and in Resources.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from .graph import PeopleIndex, written_by_user
from .members import Member, MemberError, new_member
from .resources import Shelf, ref_to
from .store import InvalidValue, Org, Person, Store, slugify, split_references

MAX_SUGGESTIONS = 30
_NAMED_RE = re.compile(r"^- \*\*(?P<name>.+?)\*\*(?: — (?P<role>.*))?$", re.M)


class OrgCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    relationship: str = Field(default="", max_length=200)  # what it is to you: "my employer", "a client"


class OrgPropertiesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    website: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    linkedin: str | None = None
    facebook: str | None = None
    instagram: str | None = None
    github: str | None = None
    related_webs: list[str] | None = None


class MemberWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person: str | None = None  # the id of someone in your circle, or
    name: str = Field(default="", max_length=1000)  # the name of someone who isn't
    role: str = Field(default="", max_length=1000)


def who(member: Member, circle: PeopleIndex) -> Person | None:
    """Who in the circle a member is: the person their line links to, or the one who has exactly their name."""
    person = circle.people.get(circle.resolve(member.person or member.name) or "")
    if person and not member.person and slugify(person.name) != slugify(member.name):
        return None  # only a nickname of theirs: it could be someone else
    return person


def member_view(member: Member, circle: PeopleIndex) -> dict[str, Any]:
    person = who(member, circle)
    return {"id": member.id, "person": person.slug if person else None, "name": person.name if person else member.name,
            "role": member.role}


def orgs_of(slug: str, shelf: Shelf) -> list[tuple[Org, str]]:
    """The organizations a person is part of, with what they do there."""
    return [(org, m.role) for org in shelf.orgs for m in org.members
            if (person := who(m, shelf.circle)) and person.slug == slug]


class Orgs:
    def __init__(self, store: Store):
        self.store = store.main
        self.db = store.orgs

    def list(self) -> list[dict[str, Any]]:
        orgs = self.db.list_orgs()
        circle = PeopleIndex(self.store.list_people() if any(org.members for org in orgs) else [])
        return [{**org.to_summary(), "members": [member_view(m, circle) for m in org.members]} for org in orgs]

    def view(self, org: Org) -> dict[str, Any]:
        """An organization as its page shows it: with its people, its notes and documents, where the [[links]] in its
        profile lead, what links to it, and who else may be part of it."""
        shelf = Shelf(self.store)
        own = [r for r in shelf.resources if r.org == org.slug]
        backlinks = shelf.backlinks(ref_to(org))
        return {
            **org.to_dict(),
            "members": [member_view(m, shelf.circle) for m in org.members],
            "links": shelf.links(org.body),
            "resources": [r.to_summary() for r in own],
            "backlinks": [ref.to_dict() for ref in backlinks if ref not in {r.ref for r in own}],
            "suggestions": self._suggestions(org, shelf.circle, {b.slug for b in backlinks if b.kind == "person"}),
        }

    # ---------------------------------------------------------------- its people
    def set_member(self, slug: str, body: MemberWrite, replaces: str | None = None) -> Org:
        """Add someone to its people, or put them in the place of the member with the id `replaces`."""
        circle = PeopleIndex(self.store.list_people())
        try:
            person = self.store.get(body.person) if body.person else who(Member(body.name.strip()), circle)
            member = new_member(person.name if person else body.name, person.slug if person else None, body.role)
        except MemberError as exc:
            raise InvalidValue(str(exc)) from exc
        with self.db.lock(slug):
            others = [m for m in self.db.read_members(slug) if m.id != replaces]
            if self._key(member, circle) in {self._key(m, circle) for m in others}:
                raise InvalidValue(f"{member.name} is already on the list.")
            return self.db.set_member(slug, member, replaces)

    @staticmethod
    def _key(member: Member, circle: PeopleIndex) -> str:
        person = who(member, circle)
        return person.slug if person else f"/{slugify(member.name)}"

    def _suggestions(self, org: Org, circle: PeopleIndex, linking: set[str]) -> list[dict[str, Any]]:
        """Who may be part of it and isn't on its list: those its sources say are, with what they do there; those in
        your circle whom its notes or profile name; and those whose own profile names it, or links to it."""
        listed = {self._key(m, circle) for m in org.members}
        found: dict[str, dict[str, Any]] = {}

        def offer(name: str, role: str, why: str) -> None:
            member = Member(name)
            key, person = self._key(member, circle), who(member, circle)
            if key in listed or key == "/":
                return
            old = found.setdefault(key, {"person": person.slug if person else None,
                                         "name": person.name if person else name, "role": role, "why": why})
            old["role"] = old["role"] or role

        for record in self.db.list_sources(org.slug):
            # What the analyzers wrote (analyzers/base.py).
            section = self.db.get_source(org.slug, record.id)[1].partition("\n## People in it\n")[2].partition("\n## ")[0]
            for named in _NAMED_RE.finditer(section):
                role = (named["role"] or "").strip()
                offer(named["name"], "" if role.casefold() == "unknown" else role, f"Named in {record.id}")
        for text in (*written_by_user(self.db, org), split_references(org.body)[0]):
            for slug in (*circle.wiki_links(text), *circle.mentions(text)):
                offer(circle.people[slug].name, "", "Named in its notes")
        this = PeopleIndex([org])
        for person in circle.people.values():
            if person.slug in linking or this.mentions(person.body):
                offer(person.name, "", "Their profile names it")
        return list(found.values())[:MAX_SUGGESTIONS]


def org_router(orgs: Orgs) -> APIRouter:
    """The routes only organizations have; subjects.py has those they share with people."""
    db, view = orgs.db, orgs.view
    router = APIRouter(prefix="/api/orgs", tags=["orgs"])

    @router.get("")
    def list_orgs():
        return orgs.list()

    @router.post("", status_code=201)
    def create_org(body: OrgCreate):
        return view(db.create(body.name, body.relationship))

    @router.patch("/{slug}/properties")
    def update_properties(slug: str, body: OrgPropertiesPatch):
        return view(db.update_properties(slug, body.model_dump(exclude_unset=True)))

    @router.post("/{slug}/members", status_code=201)
    def add_member(slug: str, body: MemberWrite):
        """Add someone to orgs/<slug>/members.md: a person in your circle, or just a name."""
        return view(orgs.set_member(slug, body))

    @router.put("/{slug}/members/{member_id}")
    def change_member(slug: str, member_id: str, body: MemberWrite):
        """Change what someone does there, or who a name is."""
        return view(orgs.set_member(slug, body, replaces=member_id))

    @router.delete("/{slug}/members/{member_id}")
    def remove_member(slug: str, member_id: str):
        return view(db.set_member(slug, None, replaces=member_id))

    return router
