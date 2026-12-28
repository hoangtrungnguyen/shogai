"""The Shōgai database: a folder of Markdown files.

Layout (one folder per person)::

    data/people/<slug>/
        profile.md          # the synthesized profile (YAML frontmatter + Markdown)
        sources/sNNN-*.md   # one analysis per ingested source (image, note, video, paper)
        media/              # original uploads (optional, SHOGAI_KEEP_MEDIA)
        history/            # previous versions of profile.md
    data/orgs/<slug>/       # an organization: the same, and members.md, who is part of it (OrgStore)
    data/.trash/            # deleted people are moved here, never hard-deleted

Everything is plain Markdown, so the folder can also be opened in Obsidian,
VS Code, or any editor.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import unicodedata
import uuid
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, ClassVar, Iterable
from urllib.parse import unquote

import yaml

from .followups import (
    FOLLOW_UPS_FILE,
    FollowUp,
    FollowUpError,
    add_task,
    new_file,
    parse_follow_ups,
    remove_task,
    set_done,
    sort_follow_ups,
    task_line,
)
from .members import MAX_MEMBERS, MEMBERS_FILE, Member, parse_members, write_members
from .properties import (ORG_PROPERTY_KEYS, PROPERTY_KEYS, apply_defaults, coerce, coerce_properties,
                         default_properties, is_empty)

PROFILE_FILE = "profile.md"
SOURCES_DIR = "sources"
MEDIA_DIR = "media"
ORGS_DIR = "orgs"
HISTORY_DIR = "history"
HISTORY_KEEP = 20
INTENTION_FILE = "intention.md"  # the user's own intention for the relationship; no AI model rewrites it
MAX_INTENTION_CHARS = 20_000
MAX_ALIASES = 12  # nicknames per person
MAX_ALIAS_LENGTH = 80  # characters; also keeps `aliases: [...]` on one line (see _represent_list)
SOURCE_LOG_HEADING = "## Source Log"
REFERENCES_HEADING = "## References"
EMPTY_PROFILE_NOTE = "> _Nothing recorded yet."  # how the placeholder of a new, empty profile starts
KEPT_EMPTY = {*PROPERTY_KEYS, *ORG_PROPERTY_KEYS}  # shown in the frontmatter without a value, to fill in by hand

KIND_ICONS = {
    "image": "🖼",
    "text": "📝",
    "video": "🎬",
    "audio": "🎙",
    "academic": "📄",
}

_SLUG_RE = re.compile(r"^[\w][\w-]{0,79}$", re.UNICODE)
_SOURCE_ID_RE = re.compile(r"^s(\d{1,6})$")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.S)
_SOURCE_LOG_RE = re.compile(r"^##\s+Source Log\s*$", re.M | re.I)
_REFERENCES_RE = re.compile(r"^##[ \t]+References[ \t]*$", re.M | re.I)
_TOP_HEADING_RE = re.compile(r"^#{1,2}[ \t]+\S", re.M)
_REF_MDLINK_RE = re.compile(r"\[([^\]]*)\]\(<?([^)>\s]+)>?[^)]*\)")
_REF_WIKI_RE = re.compile(r"\[\[([^\]|#]+)[^\]]*\]\]")
_REF_PROFILE_RE = re.compile(r"(?:^|/)([\w-]+)/profile(?:\.md)?$")  # ../<slug>/profile.md
_REF_ROUTE_RE = re.compile(r"^/people/([^/?#]+)/?$")  # a link copied from the app
_REF_BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.+)$")
_REF_NAME_END_RE = re.compile(r"\s+[—–-]\s|\s*[(:,;]")


class StoreError(Exception):
    pass


class NotFound(StoreError):
    pass


class InvalidValue(StoreError):
    """A value outside the allowed limits (the API answers 422)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _fold_char(ch: str) -> str:
    if ch in "đĐ":
        return "d"
    if "LATIN" in unicodedata.name(ch, ""):
        decomposed = unicodedata.normalize("NFKD", ch)
        return "".join(c for c in decomposed if not unicodedata.combining(c))
    return ch


class _FoldTable(dict):
    """A str.translate table for fold(), filled one character at a time."""

    def __missing__(self, code: int) -> str:
        folded = _fold_char(chr(code)).lower()
        self[code] = folded
        return folded


_FOLD_TABLE = _FoldTable()


def fold(text: str) -> str:
    """Lowercase without Latin accents, for matching: "Trương Văn Đạt" -> "truong van dat".

    Other scripts keep their marks (が stays が). Line breaks are kept, so folded text has the same lines.
    """
    text = unicodedata.normalize("NFC", text or "")
    return text.lower() if text.isascii() else text.translate(_FOLD_TABLE)


def slugify(text: str, max_len: int = 60) -> str:
    """URL/file-safe slug. Latin diacritics are folded (Nguyễn Văn Đạt -> nguyen-van-dat);
    other scripts are kept as-is (田中 太郎 -> 田中-太郎)."""
    folded = "".join(_fold_char(ch) for ch in unicodedata.normalize("NFC", text or ""))
    slug = re.sub(r"[\W_]+", "-", folded.lower(), flags=re.UNICODE)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug[:max_len].strip("-")


def safe_filename(name: str, max_len: int = 80) -> str:
    base = os.path.basename(name or "").strip()
    stem, ext = os.path.splitext(base)
    stem = slugify(stem, max_len=max_len) or "file"
    ext = re.sub(r"[^A-Za-z0-9.]", "", ext.lower())[:10]
    return f"{stem}{ext}"


def validate_slug(slug: str) -> str:
    if not slug or not _SLUG_RE.match(slug):
        raise NotFound(f"Invalid person id: {slug!r}")
    return slug


def _normalize_meta_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, list):
        return [_normalize_meta_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _normalize_meta_value(v) for k, v in value.items()}
    return value


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(text or "")
    if not match:
        return {}, text or ""
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return {str(k): _normalize_meta_value(v) for k, v in meta.items()}, match.group(2)


class _FrontmatterDumper(yaml.SafeDumper):
    """Block-style mappings (one key per line) with short scalar lists kept inline: `tags: [a, b]`."""


def _represent_list(dumper: yaml.SafeDumper, data: list) -> yaml.Node:
    inline = all(isinstance(x, (str, int, float, bool)) and len(str(x)) <= 80 for x in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=inline)


_FrontmatterDumper.add_representer(list, _represent_list)
_NUMBER_LIKE_RE = re.compile(r"[-+]?(?:0[xob][0-9a-f]+|[0-9][0-9_]*(?:\.[0-9]*)?|\.[0-9]+)(?:e[-+]?[0-9]+)?", re.I)


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.Node:
    # Quote strings such as phone numbers ("0965…") that YAML 1.2 readers (Obsidian) would turn into numbers.
    if _NUMBER_LIKE_RE.fullmatch(data):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="'")
    return dumper.represent_str(data)


_FrontmatterDumper.add_representer(str, _represent_str)
# Empty properties are written as `key:` (blank) so Obsidian shows them as empty fields.
_FrontmatterDumper.add_representer(type(None), lambda d, _v: d.represent_scalar("tag:yaml.org,2002:null", ""))


def join_frontmatter(meta: dict[str, Any], body: str) -> str:
    clean = {k: v for k, v in meta.items() if v is not None or k in KEPT_EMPTY}
    front = yaml.dump(
        clean, Dumper=_FrontmatterDumper, allow_unicode=True, sort_keys=False,
        default_flow_style=False, width=10_000,
    ).strip()
    return f"---\n{front}\n---\n\n{(body or '').strip()}\n"


def order_profile_meta(meta: dict[str, Any], properties: Iterable[str] = PROPERTY_KEYS) -> dict[str, Any]:
    """Canonical key order for profile frontmatter; every property key is present."""
    apply_defaults(meta, properties)
    order = ["name", "relationship", *properties, "aliases", "tags", "summary", "avatar", "created", "updated",
             "sources"]
    ordered = {k: meta[k] for k in order if k in meta}
    ordered.update({k: v for k, v in meta.items() if k not in ordered})
    return ordered


def strip_source_log(body: str) -> str:
    """Remove the app-managed '## Source Log' section (and everything after it)."""
    match = _SOURCE_LOG_RE.search(body or "")
    if match:
        body = body[: match.start()]
    return (body or "").rstrip()


CITATION = re.compile(r"\[(s\d+(?:\s*,\s*s\d+)*)\](?!\()", re.I)  # "[s1]" or "[s1, s4]", not a "[s1](link)"


def cited_ids(text: str) -> set[str]:
    """The sources a text cites: {"s1", "s4"} for "Likes tea [s1, s4]"."""
    return {i.strip().lower() for m in CITATION.finditer(text) for i in m.group(1).split(",")}


def split_references(body: str) -> tuple[str, str | None]:
    """Split off the '## References' section: (the rest of the body, the section's text or None).

    The section runs to the next top-level heading, so hand-written sections after it are kept.
    """
    text = body or ""
    match = _REFERENCES_RE.search(text)
    if not match:
        return text.rstrip(), None
    following = _TOP_HEADING_RE.search(text, match.end())
    end = following.start() if following else len(text)
    rest = text[: match.start()].rstrip()
    if following:
        rest = (rest + "\n\n" + text[end:].strip()).strip()
    return rest, text[match.end(): end].strip()


def place_references(rest: str, section: str | None) -> str:
    """Put the References section at the end of the body (just before the Source Log)."""
    rest = (rest or "").rstrip()
    if section is None:
        return rest
    block = f"{REFERENCES_HEADING}\n\n{section.strip()}" if section.strip() else REFERENCES_HEADING
    return f"{rest}\n\n{block}" if rest else block


def reference_link(slug: str, name: str) -> str:
    """One References line: a relative link that also works when the folder is opened in Obsidian."""
    label = " ".join(name.replace("[", "(").replace("]", ")").split())
    return f"- [{label}](../{slug}/profile.md)"


def reference_targets(section: str | None) -> list[str]:
    """What each line of a References section points at.

    Links to a profile (``../slug/profile.md``, ``/people/slug``, ``[[slug/profile]]``) give the
    slug; wiki links (``[[Name]]``) and plain bullets (``- Name — note``) give the name, which the
    graph resolves against people's names and aliases. Links to web pages and to a resource
    (``[[resources/id]]``) or an organization (``[[orgs/id]]``) are ignored.
    """
    out: list[str] = []
    for line in (section or "").splitlines():
        line = line.strip()
        if not line:
            continue
        linked = False
        for m in _REF_MDLINK_RE.finditer(line):
            linked = True
            href = unquote(m.group(2))
            hit = _REF_ROUTE_RE.match(href) or _REF_PROFILE_RE.search(href.removesuffix("/"))
            if hit:
                out.append(hit.group(1))
        for m in _REF_WIKI_RE.finditer(line):
            linked = True
            parts = [x.strip() for x in m.group(1).strip().removesuffix(".md").split("/") if x.strip()]
            if parts and parts[-2:-1] not in (["resources"], ["orgs"]):
                out.append(parts[-2] if len(parts) > 1 and parts[-1].lower() == "profile" else parts[-1])
        if not linked:
            bullet = _REF_BULLET_RE.match(line)
            if bullet:
                name = _REF_NAME_END_RE.split(bullet.group(1).replace("*", "").replace("_", " "), maxsplit=1)[0]
                if name.strip():
                    out.append(" ".join(name.split()))
    return _dedupe(out)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value)]


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(item.strip())
    return out


def _name_key(text: str) -> str:
    """How names are compared: case, accents and punctuation ignored (Bé Na = be-na = BE NA)."""
    return slugify(text, max_len=10_000) or text.casefold()


def clean_aliases(name: str, aliases: Iterable[Any]) -> list[str]:
    """Tidy the nicknames a user gives a person: spaces trimmed and collapsed, blanks dropped, repeats
    dropped ignoring case, and so is the person's own name (ignoring case and accents too).

    Raises InvalidValue past MAX_ALIASES nicknames or MAX_ALIAS_LENGTH characters in one.
    """
    name_key = _name_key(name)
    kept: list[str] = []
    for alias in aliases:
        text = unicodedata.normalize("NFC", str(alias or ""))
        text = " ".join("".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in text).split())
        if text and _name_key(text) != name_key:
            kept.append(text)
    kept = _dedupe(kept)
    if any(len(text) > MAX_ALIAS_LENGTH for text in kept):
        raise InvalidValue(f"A nickname can be at most {MAX_ALIAS_LENGTH} characters long.")
    if len(kept) > MAX_ALIASES:
        raise InvalidValue(f"A person can have at most {MAX_ALIASES} nicknames.")
    return kept


@dataclass
class SourceRecord:
    id: str
    n: int
    kind: str
    title: str
    summary: str
    created: str
    filename: str
    original: str | None = None
    media: str | None = None
    note: str | None = None
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "created": self.created,
            "filename": self.filename,
            "original": self.original,
            "media": self.media,
            "note": self.note,
            "url": self.url,
        }


@dataclass
class Person:
    kind: ClassVar[str] = "person"
    slug: str
    name: str
    relationship: str = ""
    aliases: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    avatar: str | None = None
    created: str = ""
    updated: str = ""
    source_count: int = 0
    properties: dict[str, Any] = field(default_factory=default_properties)
    references: list[str] = field(default_factory=list)  # targets listed under '## References'
    follow_ups: list[FollowUp] = field(default_factory=list)  # follow-ups.md: open ones first, soonest first
    intention: str = ""  # intention.md: what the user wants for / from this relationship
    intention_updated: str = ""
    body: str = ""
    raw: str = ""

    @property
    def ref(self) -> str:
        """What it goes by where a person or an organization can be meant (Store.ref)."""
        return self.slug

    def to_summary(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "relationship": self.relationship,
            "aliases": self.aliases,
            "tags": self.tags,
            "summary": self.summary,
            "avatar": self.avatar,
            "created": self.created,
            "updated": self.updated,
            "source_count": self.source_count,
            "properties": self.properties,
            "open_follow_ups": sum(1 for f in self.follow_ups if f.open),
            "next_follow_up": next((f.to_dict() for f in self.follow_ups if f.open), None),
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.to_summary(), "follow_ups": [f.to_dict() for f in self.follow_ups],
                "intention": self.intention, "intention_updated": self.intention_updated or None,
                "body": self.body, "raw": self.raw}


@dataclass
class Org(Person):
    """An organization: a company, a school, a club… ``relationship`` is what it is to the user ("my employer")."""

    kind: ClassVar[str] = "org"
    members: list[Member] = field(default_factory=list)  # members.md

    @property
    def ref(self) -> str:
        return f"{ORGS_DIR}/{self.slug}"

    def to_summary(self) -> dict[str, Any]:
        summary = super().to_summary()
        del summary["open_follow_ups"], summary["next_follow_up"]
        return {**summary, "ref": self.ref}

    def to_dict(self) -> dict[str, Any]:
        return {**self.to_summary(), "body": self.body, "raw": self.raw}


class Store:
    """The people. `orgs` keeps the organizations the same way, in a folder of their own."""

    kind = "person"
    noun = "person"
    folder = "people"
    property_keys: ClassVar[list[str]] = PROPERTY_KEYS

    def __init__(self, root: Path):
        self.root = Path(root)
        self.people_dir = self.root / self.folder
        self.trash_dir = self.root / ".trash"
        self.previews_dir = self.root / ".cache" / "previews"  # PNGs of HEIC photos, by slug
        self._global_lock = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}
        self._notes = _NotesIndex(self)
        self._pair()

    def _pair(self) -> None:
        self.people_dir.mkdir(parents=True, exist_ok=True)
        self.main: Store = self
        self.orgs = OrgStore(self)

    # Where a person or an organization can be meant (jobs, search hits, the advisor's focus), a person goes by their
    # slug and an organization by orgs/<slug>, as in [[links]].
    def ref(self, slug: str) -> str:
        return slug if self.kind == "person" else f"{self.folder}/{slug}"

    def locate(self, ref: str) -> tuple[Store, str]:
        """The store and the slug behind a ref (people/<slug> and a link's /orgs/<slug> will do too)."""
        folder, _, slug = (ref or "").strip().strip("/").rpartition("/")
        return (self.orgs, slug) if folder == ORGS_DIR else (self.main, slug if folder == "people" else ref)

    # ------------------------------------------------------------------ paths
    def lock(self, slug: str) -> threading.RLock:
        with self._global_lock:
            return self._locks.setdefault(slug, threading.RLock())

    def person_dir(self, slug: str) -> Path:
        return self.people_dir / validate_slug(slug)

    def profile_path(self, slug: str) -> Path:
        return self.person_dir(slug) / PROFILE_FILE

    def exists(self, slug: str) -> bool:
        try:
            return self.profile_path(slug).is_file()
        except NotFound:
            return False

    def _require(self, slug: str) -> Path:
        path = self.profile_path(slug)
        if not path.is_file():
            raise NotFound(f"No {self.noun} with id {slug!r}")
        return path

    # ----------------------------------------------------------------- people
    def list_people(self) -> list[Person]:
        people: list[Person] = []
        for child in sorted(self.people_dir.iterdir()) if self.people_dir.is_dir() else []:
            if child.is_dir() and (child / PROFILE_FILE).is_file() and _SLUG_RE.match(child.name):
                try:
                    people.append(self.get(child.name))
                except StoreError:
                    continue
        people.sort(key=lambda p: p.name.lower())
        return people

    def get(self, slug: str) -> Person:
        path = self._require(slug)
        raw = path.read_text(encoding="utf-8")
        meta, body = split_frontmatter(raw)
        body = strip_source_log(body).strip()
        intention, intention_updated = self.read_intention(slug)
        return Person(
            slug=slug,
            name=str(meta.get("name") or slug),
            relationship=str(meta.get("relationship") or ""),
            aliases=_as_list(meta.get("aliases")),
            tags=_as_list(meta.get("tags")),
            summary=str(meta.get("summary") or ""),
            avatar=meta.get("avatar") or None,
            created=str(meta.get("created") or ""),
            updated=str(meta.get("updated") or ""),
            source_count=len(self._source_files(slug)),
            properties=coerce_properties(meta, self.property_keys),
            references=reference_targets(split_references(body)[1]),
            follow_ups=self.list_follow_ups(slug),
            intention=intention,
            intention_updated=intention_updated,
            body=body,
            raw=raw,
        )

    def create(
        self,
        name: str,
        relationship: str = "",
        aliases: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> Person:
        name = (name or "").strip()
        if not name:
            raise StoreError("Name is required")
        with self._global_lock:
            base = slugify(name) or self.noun
            slug, i = base, 2
            while (self.people_dir / slug).exists():
                slug = f"{base}-{i}"
                i += 1
            pdir = self.people_dir / slug
            (pdir / SOURCES_DIR).mkdir(parents=True)
            stamp = now_iso()
            meta = {
                "name": name,
                "relationship": (relationship or "").strip(),
                "aliases": _dedupe(aliases or []),
                "tags": _dedupe(tags or []),
                **default_properties(self.property_keys),
                "summary": "",
                "avatar": None,
                "created": stamp,
                "updated": stamp,
                "sources": 0,
            }
            body = (
                f"# {name}\n\n{EMPTY_PROFILE_NOTE} Feed Shōgai photos, personal notes, videos "
                f"or papers about {name} to build this profile._"
            )
            atomic_write(pdir / PROFILE_FILE, join_frontmatter(
                order_profile_meta(meta, self.property_keys), body + "\n\n" + self._render_source_log(slug)))
        return self.get(slug)

    def save_profile(
        self,
        slug: str,
        *,
        body: str | None = None,
        meta_updates: dict[str, Any] | None = None,
        backup: bool = True,
        touch: bool = True,
    ) -> Person:
        with self.lock(slug):
            path = self._require(slug)
            raw = path.read_text(encoding="utf-8")
            meta, old_body = split_frontmatter(raw)
            if backup:
                self._backup(slug, raw)
            for key, value in (meta_updates or {}).items():
                meta[key] = value
            if touch or not meta.get("updated"):
                meta["updated"] = now_iso()
            meta["sources"] = len(self._source_files(slug))
            rest, references = split_references(strip_source_log(old_body))
            if body is not None:
                new_rest, new_references = split_references(strip_source_log(body))
                # A new body without a References section (e.g. from the synthesizer) keeps the links.
                rest, references = new_rest, references if new_references is None else new_references
            new_body = place_references(rest, references)
            atomic_write(path, join_frontmatter(order_profile_meta(meta, self.property_keys),
                                                new_body + "\n\n" + self._render_source_log(slug)))
        return self.get(slug)

    def write_raw(self, slug: str, text: str) -> Person:
        """Replace profile.md with user-edited Markdown (frontmatter must keep a name)."""
        with self.lock(slug):
            path = self._require(slug)
            old_meta, _ = split_frontmatter(path.read_text(encoding="utf-8"))
            meta, body = split_frontmatter(text)
            if not str(meta.get("name") or "").strip():
                raise StoreError("The frontmatter must contain a 'name' field.")
            meta.setdefault("created", old_meta.get("created") or now_iso())
            meta["aliases"] = _as_list(meta.get("aliases"))
            meta["tags"] = _as_list(meta.get("tags"))
            self._backup(slug, path.read_text(encoding="utf-8"))
            meta["updated"] = now_iso()
            meta["sources"] = len(self._source_files(slug))
            apply_defaults(meta, self.property_keys)  # keep every property present
            body = place_references(*split_references(strip_source_log(body)))
            atomic_write(path, join_frontmatter(meta, body + "\n\n" + self._render_source_log(slug)))
        return self.get(slug)

    def update_properties(self, slug: str, updates: dict[str, Any]) -> Person:
        """Set properties (validated/normalized); unknown keys are rejected."""
        unknown = set(updates) - set(self.property_keys)
        if unknown:
            raise StoreError(f"Unknown properties: {', '.join(sorted(unknown))}")
        return self.save_profile(slug, meta_updates={k: coerce(k, v) for k, v in updates.items()})

    def set_aliases(self, slug: str, aliases: Iterable[Any]) -> Person:
        """Replace the person's aliases (nicknames) with a tidied copy of `aliases` (see clean_aliases)."""
        with self.lock(slug):
            person = self.get(slug)
            cleaned = clean_aliases(person.name, aliases)
            if cleaned == person.aliases:
                return person  # nothing changed: no backup, so history keeps its real versions
            return self.save_profile(slug, meta_updates={"aliases": cleaned})

    # ------------------------------------------------------------- follow-ups
    # Check-ins and promises live in people/<slug>/follow-ups.md (see followups.py), not in profile.md, so
    # Gemini never sees or rewrites them. The `follow_up` property follows them: adding one turns it on, and
    # ticking off or deleting the last open one turns it off. Without open ones, the user sets it by hand.

    # ------------------------------------------------------------- intention
    # intention.md holds what the user wants for this relationship, in their own words. It is theirs alone:
    # the synthesizer and the review agent never see or rewrite it; the advisor reads it.

    def intention_path(self, slug: str) -> Path:
        return self.person_dir(slug) / INTENTION_FILE

    def read_intention(self, slug: str) -> tuple[str, str]:
        """(text, when it was last saved); empty strings when there is none."""
        path = self.intention_path(slug)
        if not path.is_file():
            return "", ""
        meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        return body.strip(), str(meta.get("updated") or "")

    def set_intention(self, slug: str, text: str, *, touch: bool = True) -> Person:
        """Save the user's intention (empty removes it); the previous version goes to history/."""
        text = (text or "").replace("\r\n", "\n").strip()
        if len(text) > MAX_INTENTION_CHARS:
            raise InvalidValue(f"The intention is too long (at most {MAX_INTENTION_CHARS} characters).")
        with self.lock(slug):
            self._require(slug)
            path = self.intention_path(slug)
            _, updated = self.read_intention(slug)
            if path.is_file():
                old = path.read_text(encoding="utf-8")
                if split_frontmatter(old)[1].strip() == text:
                    return self.get(slug)
                self._backup_file(slug, "intention", old)
            if text:
                atomic_write(path, join_frontmatter({"updated": now_iso() if touch else updated}, text))
            else:
                path.unlink(missing_ok=True)
        return self.get(slug)

    def follow_ups_path(self, slug: str) -> Path:
        return self.person_dir(slug) / FOLLOW_UPS_FILE

    def list_follow_ups(self, slug: str) -> list[FollowUp]:
        """Open follow-ups first, soonest first; then done ones, latest first."""
        path = self.follow_ups_path(slug)
        return sort_follow_ups(parse_follow_ups(path.read_text(encoding="utf-8"))) if path.is_file() else []

    def add_follow_up(
        self,
        slug: str,
        *,
        kind: str,
        title: str,
        day: str,
        start: str | None = None,
        end: str | None = None,
        note: str = "",
    ) -> tuple[Person, FollowUp]:
        """Add an open follow-up; returns the person and the new follow-up. Raises InvalidValue for bad values."""
        try:
            line = task_line(kind=kind, title=title, day=day, start=start, end=end, note=note)
        except FollowUpError as exc:
            raise InvalidValue(str(exc)) from exc
        with self.lock(slug):
            person = self.get(slug)
            path = self.follow_ups_path(slug)
            text = path.read_text(encoding="utf-8") if path.is_file() else new_file(person.name)
            text = add_task(text, line)
            atomic_write(path, text)
            added = parse_follow_ups(text)[-1]  # add_task puts it after the last task
            return self._follow_flag(slug, had_open=any(f.open for f in person.follow_ups)), added

    def set_follow_up_done(self, slug: str, item_id: str, done: bool) -> Person:
        """Tick (or untick) a follow-up in follow-ups.md."""
        with self.lock(slug):
            text, item = self._follow_up(slug, item_id)
            had_open = any(f.open for f in parse_follow_ups(text))
            if item.done != done:
                atomic_write(self.follow_ups_path(slug), set_done(text, item, done))
            return self._follow_flag(slug, had_open=had_open)

    def delete_follow_up(self, slug: str, item_id: str) -> Person:
        """Remove a follow-up's line from follow-ups.md."""
        with self.lock(slug):
            text, item = self._follow_up(slug, item_id)
            had_open = any(f.open for f in parse_follow_ups(text))
            atomic_write(self.follow_ups_path(slug), remove_task(text, item))
            return self._follow_flag(slug, had_open=had_open)

    def _follow_up(self, slug: str, item_id: str) -> tuple[str, FollowUp]:
        self._require(slug)
        path = self.follow_ups_path(slug)
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        for item in parse_follow_ups(text):
            if item.id == item_id:
                return text, item
        raise NotFound("That follow-up isn't in follow-ups.md any more (it was edited or removed). Reload to see the list.")

    def _follow_flag(self, slug: str, *, had_open: bool) -> Person:
        """Keep the `follow_up` property in step with the open follow-ups; returns the person as saved."""
        person = self.get(slug)
        has_open = any(f.open for f in person.follow_ups)
        flag = person.properties["follow_up"]
        if has_open and not flag:
            value = True
        elif had_open and not has_open and flag:
            value = False
        else:
            return person
        # A flag that follows the list isn't an edit of the profile: no `updated` change, no history version.
        return self.save_profile(slug, meta_updates={"follow_up": value}, touch=False, backup=False)

    def fill_properties(self, slug: str, found: dict[str, Any]) -> list[str]:
        """Fill only properties that are still empty (never overwrite the user's values).
        related_webs is merged. Returns the keys that changed."""
        with self.lock(slug):
            current = self.get(slug).properties
            updates: dict[str, Any] = {}
            for key, value in found.items():
                if key not in self.property_keys:
                    continue
                value = coerce(key, value)
                if key == "related_webs":
                    merged = current["related_webs"] + [u for u in value if u not in current["related_webs"]]
                    if merged != current["related_webs"]:
                        updates[key] = merged
                elif is_empty(key, current.get(key)) and not is_empty(key, value):
                    updates[key] = value
            if updates:
                self.save_profile(slug, meta_updates=updates)
            return list(updates)

    def ensure_properties(self, slug: str) -> bool:
        """Add any missing property keys to profile.md. Returns True if the file changed."""
        with self.lock(slug):
            meta, _ = split_frontmatter(self._require(slug).read_text(encoding="utf-8"))
            if all(k in meta for k in self.property_keys):
                return False
            self.save_profile(slug)
            return True

    def add_references(self, slug: str, links: list[tuple[str, str]]) -> list[str]:
        """Append (slug, name) links to the person's References section; return the slugs added.

        Slugs already listed are skipped. Adding links doesn't count as an edit of the profile.
        """
        with self.lock(slug):
            person = self.get(slug)
            listed = set(person.references)
            new: list[tuple[str, str]] = []
            for target, name in links:
                if target != slug and target not in listed and self.exists(target):
                    listed.add(target)
                    new.append((target, name))
            if new:
                self.append_references(slug, [reference_link(target, name) for target, name in new])
        return [target for target, _ in new]

    def append_references(self, slug: str, lines: list[str]) -> None:
        """Add lines to the person's References section. This doesn't count as an edit of the profile."""
        with self.lock(slug):
            rest, section = split_references(self.get(slug).body)
            section = "\n".join([section, *lines] if section else lines)
            self.save_profile(slug, body=place_references(rest, section), touch=False)

    def rewrite_texts(self, change: Callable[[str], str]) -> None:
        """Run a change over what is written about people: profiles, intentions and source notes (a resource was
        renamed: the links to it). The earlier versions go to history/; dates stay, since nothing new was said."""
        for slug in [p.slug for p in self.list_people()]:
            with self.lock(slug):
                person = self.get(slug)
                if (body := change(person.body)) != person.body:
                    self.save_profile(slug, body=body, touch=False)
                if (intention := change(person.intention)) != person.intention:
                    self.set_intention(slug, intention, touch=False)
                for record in self.list_sources(slug):
                    meta, text = split_frontmatter(self.get_source(slug, record.id)[1])
                    new = {**meta, "note": change(record.note)} if isinstance(record.note, str) else meta
                    if new != meta or change(text) != text:
                        self.write_source(slug, record.id, join_frontmatter(new, change(text)))

    def delete(self, slug: str) -> Path:
        with self.lock(slug):
            pdir = self._require(slug).parent
            self.trash_dir.mkdir(parents=True, exist_ok=True)
            target = self.trash_dir / f"{slug}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            shutil.move(str(pdir), str(target))
            return target

    def _backup(self, slug: str, raw: str) -> None:
        self._backup_file(slug, "profile", raw)

    def _backup_file(self, slug: str, name: str, old: str) -> None:
        """Keep the last HISTORY_KEEP versions of a file as history/<name>-<when>.md."""
        hdir = self.person_dir(slug) / HISTORY_DIR
        atomic_write(hdir / f"{name}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.md", old)
        for stale in sorted(hdir.glob(f"{name}-*.md"))[:-HISTORY_KEEP]:
            stale.unlink(missing_ok=True)

    def resolve(self, ref: str, partial: bool = True) -> str | None:
        """Find a person's slug from a slug, name, alias, or (with `partial`) unambiguous partial name."""
        ref = (ref or "").strip()
        if not ref:
            return None
        slug = slugify(ref)
        if slug == ref and self.exists(ref):  # a slug as is ("Akinaga" would match the folder on macOS too)
            return ref
        if slug and self.exists(slug):
            return slug
        needle = ref.lower()
        people = self.list_people()
        for p in people:
            if needle == p.name.lower() or needle in (a.lower() for a in p.aliases):
                return p.slug
        parts = [
            p for p in people
            if needle in p.name.lower() or any(needle in a.lower() for a in p.aliases)
        ] if partial else []
        return parts[0].slug if len(parts) == 1 else None

    # ---------------------------------------------------------------- sources
    def _source_files(self, slug: str) -> list[Path]:
        sdir = self.person_dir(slug) / SOURCES_DIR
        if not sdir.is_dir():
            return []
        return sorted(p for p in sdir.glob("s*.md") if p.is_file())

    def _read_source_record(self, path: Path) -> SourceRecord | None:
        meta, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        sid = str(meta.get("id") or path.name.split("-", 1)[0])
        match = _SOURCE_ID_RE.match(sid.lower())
        if not match:
            return None
        return SourceRecord(
            id=f"s{int(match.group(1))}",
            n=int(match.group(1)),
            kind=str(meta.get("kind") or "text"),
            title=str(meta.get("title") or path.stem),
            summary=str(meta.get("summary") or ""),
            created=str(meta.get("created") or ""),
            filename=path.name,
            original=meta.get("original"),
            media=meta.get("media"),
            note=meta.get("note"),
            url=meta.get("url"),
        )

    def list_sources(self, slug: str) -> list[SourceRecord]:
        self._require(slug)
        records = [r for r in (self._read_source_record(p) for p in self._source_files(slug)) if r]
        records.sort(key=lambda r: r.n)
        return records

    def get_source(self, slug: str, source_id: str) -> tuple[SourceRecord, str]:
        match = _SOURCE_ID_RE.match((source_id or "").strip().lower())
        if not match:
            raise NotFound(f"Invalid source id {source_id!r}")
        n = int(match.group(1))
        for record in self.list_sources(slug):
            if record.n == n:
                path = self.person_dir(slug) / SOURCES_DIR / record.filename
                return record, path.read_text(encoding="utf-8")
        raise NotFound(f"No source {source_id!r} for {slug!r}")

    def add_source(
        self,
        slug: str,
        *,
        kind: str,
        title: str,
        summary: str,
        markdown: str,
        original: str | None = None,
        media: str | None = None,
        note: str | None = None,
        url: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> SourceRecord:
        with self.lock(slug):
            self._require(slug)
            existing = self.list_sources(slug)
            # Not the number of a deleted source the profile still cites: its lines would then cite this one.
            cited = cited_ids(self.get(slug).body)
            deleted = (int(m[1]) for p in (self.trash_dir / f"{slug}-sources").glob("*.md")
                       if (m := re.search(r"-s(\d+)-", p.name)) and f"s{int(m[1])}" in cited)
            n = max((*(r.n for r in existing), *deleted), default=0) + 1
            sid = f"s{n}"
            filename = f"s{n:03d}-{kind}-{slugify(title, max_len=40) or 'source'}.md"
            meta: dict[str, Any] = {
                "id": sid,
                self.kind: slug,
                "kind": kind,
                "title": title.strip() or f"{kind} source",
                "summary": summary.strip(),
                "created": now_iso(),
                "original": original,
                "media": media,
                "url": url,
                "note": note or None,
            }
            meta.update(extra or {})
            atomic_write(self.person_dir(slug) / SOURCES_DIR / filename, join_frontmatter(meta, markdown))
            return SourceRecord(
                id=sid,
                n=n,
                kind=kind,
                title=meta["title"],
                summary=meta["summary"],
                created=meta["created"],
                filename=filename,
                original=original,
                media=media,
                note=note,
                url=url,
            )

    def source_path(self, slug: str, source_id: str) -> Path:
        record, _ = self.get_source(slug, source_id)
        return self.person_dir(slug) / SOURCES_DIR / record.filename

    def write_source(self, slug: str, source_id: str, text: str) -> SourceRecord:
        """Replace a source note (frontmatter and analysis) with edited Markdown; the old one goes to history/."""
        with self.lock(slug):
            record, old = self.get_source(slug, source_id)
            meta, _ = split_frontmatter(text)
            if str(meta.get("id") or "").strip().lower() != record.id:
                raise InvalidValue(f"The frontmatter of {record.id} must keep 'id: {record.id}'.")
            hdir = self.person_dir(slug) / HISTORY_DIR
            hdir.mkdir(parents=True, exist_ok=True)
            atomic_write(hdir / f"{record.id}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.md", old)
            atomic_write(self.person_dir(slug) / SOURCES_DIR / record.filename, text)
            self.save_profile(slug, backup=False, touch=False)  # the Source Log shows its title and summary
            return self.get_source(slug, record.id)[0]

    def trash_source(self, slug: str, source_id: str) -> Path:
        """Move a source note to the trash (the Source Log drops it); return where it went."""
        with self.lock(slug):
            record, _ = self.get_source(slug, source_id)
            src = self.person_dir(slug) / SOURCES_DIR / record.filename
            trash = self.trash_dir / f"{slug}-sources"
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{now_iso().replace(':', '')}-{record.filename}"
            shutil.move(str(src), str(target))
            self.save_profile(slug)
            return target

    def restore_source(self, slug: str, trashed: Path, filename: str) -> SourceRecord:
        """Put a source note moved to the trash by `trash_source` back."""
        with self.lock(slug):
            self._require(slug)
            dest = self.person_dir(slug) / SOURCES_DIR / filename
            if not trashed.is_file():
                raise NotFound("The removed source is no longer in the trash.")
            record = self._read_source_record(trashed)
            if record is None:
                raise InvalidValue("The removed source has no valid id.")
            if dest.exists() or any(r.n == record.n for r in self.list_sources(slug)):
                raise InvalidValue(f"Another source already uses {record.id}; cannot restore it.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(trashed), str(dest))
            self.save_profile(slug)
            return self.get_source(slug, record.id)[0]

    def _render_source_log(self, slug: str) -> str:
        records = [r for r in (self._read_source_record(p) for p in self._source_files(slug)) if r]
        records.sort(key=lambda r: r.n)
        lines = [SOURCE_LOG_HEADING, "", "_Managed by Shōgai — every claim above cites one of these sources._", ""]
        if not records:
            lines.append("_No sources yet._")
        for r in records:
            day = r.created[:10]
            icon = KIND_ICONS.get(r.kind, "•")
            summary = f" — {r.summary}" if r.summary else ""
            lines.append(
                f"- **[{r.id}]** {day} · {icon} {r.kind} · [{r.title}]({SOURCES_DIR}/{r.filename}){summary}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------ media
    def media_dir(self, slug: str) -> Path:
        return self.person_dir(slug) / MEDIA_DIR

    def new_media_path(self, slug: str, original_name: str) -> Path:
        self._require(slug)
        mdir = self.media_dir(slug)
        mdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return mdir / f"{stamp}-{uuid.uuid4().hex[:4]}-{safe_filename(original_name)}"

    def list_media(self, slug: str) -> list[dict[str, Any]]:
        self._require(slug)
        mdir = self.media_dir(slug)
        if not mdir.is_dir():
            return []
        return [
            {"name": p.name, "size": p.stat().st_size, "path": f"{MEDIA_DIR}/{p.name}"}
            for p in sorted(mdir.iterdir())
            if p.is_file() and not p.name.startswith(".")
        ]

    def media_file(self, slug: str, name: str) -> Path:
        self._require(slug)
        mdir = self.media_dir(slug).resolve()
        path = (mdir / os.path.basename(name or "")).resolve()
        if path.parent != mdir or not path.is_file():
            raise NotFound(f"No media file {name!r}")
        return path

    def trash_media(self, slug: str, name: str) -> dict[str, Any]:
        """Move a stored original to the trash, with the source notes made from it (the Source Log drops
        them; a rebuild drops their facts from the profile). It also stops being the profile picture."""
        with self.lock(slug):
            path = self.media_file(slug, name)
            rel = f"{MEDIA_DIR}/{path.name}"
            sources = [r.id for r in self.list_sources(slug) if str(r.media or "").removeprefix("../") == rel]
            for sid in sources:
                self.trash_source(slug, sid)
            trash = self.trash_dir / f"{slug}-media"
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{now_iso().replace(':', '')}-{path.name}"
            shutil.move(str(path), str(target))
            avatar_cleared = str(self.get(slug).avatar or "").removeprefix("../") == rel
            if avatar_cleared:
                self.save_profile(slug, meta_updates={"avatar": None}, touch=False)
        (self.previews_dir / slug / f"{path.name}.png").unlink(missing_ok=True)  # a HEIC's PNG preview
        return {"deleted": path.name, "trashed": str(target), "sources": sources, "avatar_cleared": avatar_cleared}

    # ----------------------------------------------------------------- search
    # Both searches fold accents and case ("truong" finds "Trương", "dat" finds "Đạt") and match each word
    # from the start of a word, so "uyen" finds Uyên but not every Nguyễn. Words in scripts written without
    # spaces (Chinese, Japanese…) match anywhere. The text comes from an in-memory index of the notes, about people
    # and about organizations, that re-reads only the files changed since the last search. `person` in a hit is a ref.

    def search(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Keyword search over every line of every profile and source note (the advisor's search_notes tool).

        Lines with more of the words come first; each hit has the line before and after as context.
        """
        terms, _ = _query(query)
        if not terms:
            return []
        hits: list[tuple[int, dict[str, Any]]] = []
        for name, slug, notes in self._notes.people():
            for note in notes:
                if not any(t in note.text for t in terms):
                    continue
                for i, found in sorted(note.occurrences(terms).items()):
                    score = len({k for k, _ in found}) * 10 + len(found)
                    context = " ".join(x.strip() for x in note.lines[max(0, i - 1): i + 2] if x.strip())
                    hits.append((score, {
                        "person": slug,
                        "name": name,
                        "source_id": note.source_id,
                        "file": note.file,
                        "line": i + 1,
                        "snippet": context[:400],
                    }))
        hits.sort(key=lambda h: h[0], reverse=True)
        out, seen = [], set()
        for _, hit in hits:
            key = (hit["file"], hit["snippet"])
            if key in seen:
                continue
            seen.add(key)
            out.append(hit)
            if len(out) >= limit:
                break
        return out

    def search_notes(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """The notes that mention every word of the query, best first (the quick search).

        One hit per note (a source, or the profile itself): its best line as plain text, cut around the best
        match, with where the words start in it (`ranges`, code point offsets). Only what you'd read on the page
        counts, not the frontmatter, a profile's title (the name) or its Source Log.

        Lines rank by how they match: the words as a phrase, then each word capitalized like a name ("Trương",
        not "trường"), with the accents you typed, and whole rather than the start of a longer word. A note that
        mentions the words on several lines gets a little more, ties go to the newer note, and at most two notes
        per person come before everyone else's best ones, so a common name lists several people.
        """
        terms, typed = _query(query)
        if not terms or limit < 1:
            return []
        found: list[tuple[int, str, str, str, _Note, int, str, list[list[int]], int]] = []
        for name, slug, notes in self._notes.people():
            for note in notes:
                if not all(t in note.text for t in terms):
                    continue
                best: tuple[int, int, str, list[list[int]], int] | None = None
                mentions = 0
                for i in sorted(note.occurrences(terms)):
                    if not note.content[i]:
                        continue
                    plain = _plain(note.lines[i])
                    folded, spots = _locate(plain, terms)
                    if len({k for k, _, _ in spots}) < len(terms):
                        continue  # the words were in markup, e.g. a link target
                    mentions += 1
                    score, anchor = _rate(plain, folded, spots, terms, typed)
                    if best is None or score > best[0]:
                        best = (score, i, plain, _merge([[s, e] for _, s, e in spots]), anchor)
                if best:
                    score, i, plain, ranges, anchor = best
                    found.append((score + min(mentions - 1, 3), note.date, name, slug, note, i, plain, ranges, anchor))
        found.sort(key=lambda f: f[1], reverse=True)  # newer first among equals (the sorts are stable)
        found.sort(key=lambda f: f[0], reverse=True)
        first, rest, per_person = [], [], Counter[str]()
        for hit in found:
            per_person[hit[3]] += 1
            (first if per_person[hit[3]] <= 2 else rest).append(hit)
        results = []
        for _, when, name, slug, note, i, plain, ranges, anchor in (first + rest)[:limit]:
            snippet, ranges = _cut(plain, ranges, anchor)
            results.append({
                "person": slug,
                "name": name,
                "source_id": note.source_id,
                "title": note.title,
                "kind": note.kind,
                "date": when,
                "file": note.file,
                "line": i + 1,
                "snippet": snippet,
                "ranges": ranges,
            })
        return results

    def index_notes(self) -> int:
        """Read every note into the search index now (on startup, so the first search is quick); how many."""
        return sum(len(notes) for _, _, notes in self._notes.people())


class OrgStore(Store):
    """The organizations. Each has a folder like a person's, data/orgs/<slug>/, so their notes, media, history and
    trash work the same, and members.md: who is part of it (see members.py)."""

    kind = "org"
    noun = "organization"
    folder = ORGS_DIR
    property_keys = ORG_PROPERTY_KEYS

    def __init__(self, main: Store):
        self.main = main
        super().__init__(main.root)
        self.trash_dir = main.trash_dir / self.folder
        self.previews_dir = main.previews_dir / self.folder

    def _pair(self) -> None:
        self.orgs = self  # its folder comes with the first organization

    def get(self, slug: str) -> Org:
        return Org(**vars(super().get(slug)), members=self.read_members(slug))

    def list_orgs(self) -> list[Org]:
        return self.list_people()  # type: ignore[return-value]

    def create(self, name: str, relationship: str = "", aliases: list[str] | None = None,
               tags: list[str] | None = None) -> Org:
        with self._global_lock:
            key = _name_key(name or "")
            if key and any(_name_key(org.name) == key for org in self.list_people()):
                raise InvalidValue(f"You already have an organization called “{' '.join(name.split())}”.")
            return super().create(name, relationship, aliases, tags)  # type: ignore[return-value]

    def members_path(self, slug: str) -> Path:
        return self.person_dir(slug) / MEMBERS_FILE

    def read_members(self, slug: str) -> list[Member]:
        path = self.members_path(slug)
        return parse_members(path.read_text(encoding="utf-8")) if path.is_file() else []

    def set_member(self, slug: str, member: Member | None, replaces: str | None = None) -> Org:
        """Add someone to the list of people. With `replaces` (a member's id), put them in that line's place, or with
        no `member`, take that line out. The previous version of the file goes to history/."""
        with self.lock(slug):
            members = self.read_members(slug)
            if replaces is None:
                if len(members) >= MAX_MEMBERS:
                    raise InvalidValue(f"An organization can list at most {MAX_MEMBERS} people.")
                members += [member] if member else []
            else:
                at = next((i for i, m in enumerate(members) if m.id == replaces), None)
                if at is None:
                    raise NotFound("They aren't on the list any more. Reload the page.")
                if member:  # keep what is written below the line
                    member.lines += members[at].lines[1:]
                members[at: at + 1] = [member] if member else []
            path = self.members_path(slug)
            old = path.read_text(encoding="utf-8") if path.is_file() else ""
            if old:
                self._backup_file(slug, "members", old)
            atomic_write(path, write_members(old, self.get(slug).name, members))
            return self.get(slug)


# ------------------------------------------------------------------- search
_TERM_RE = re.compile(r"[^\W_]+")
MAX_TERMS = 8
SNIPPET_WIDTH = 160
SNIPPET_LEAD = 30
_MD_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)*")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_WIKI_RE = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_MARK_RE = re.compile(r"\*\*|__|`|(?<![^\W_])[*_]|[*_](?![^\W_])")


def _query(query: str) -> tuple[list[str], list[str | None]]:
    """The words of a search, folded, without repeats or one-letter words; and each as typed (lowercase) when
    that had accents ("Trương" -> "truong", "trương"), else None."""
    terms: list[str] = []
    typed: list[str | None] = []
    for word in _TERM_RE.findall(unicodedata.normalize("NFC", query or "").lower()):
        parts = _TERM_RE.findall(fold(word))
        for term in parts:
            if len(term) > 1 and term not in terms:
                terms.append(term)
                typed.append(word if len(parts) == 1 and word != term else None)
    return terms[:MAX_TERMS], typed[:MAX_TERMS]


def _find_term(text: str, term: str) -> Iterator[int]:
    """Where `term` starts a word of the folded `text`. Terms in scripts written without spaces between words
    (anything that doesn't fold to ASCII, e.g. Chinese or Japanese) match anywhere."""
    anywhere = not term[0].isascii()
    i = text.find(term)
    while i >= 0:
        if anywhere or i == 0 or not text[i - 1].isalnum():
            yield i
        i = text.find(term, i + 1)


@dataclass
class _Note:
    """A profile or source note, read and folded for searching."""

    stamp: tuple[int, int]  # (mtime_ns, size) of the file when it was read
    file: str  # relative to the data folder: people/<slug>/sources/s001-….md
    source_id: str | None  # None for profile.md
    n: int  # the source's number; 0 for profile.md
    title: str | None  # the source's title
    kind: str | None  # the source's kind
    date: str  # when the source was added, or when the profile last changed
    name: str  # profile.md: the person's name
    lines: list[str]
    text: str  # the lines folded, joined by "\n"
    starts: list[int]  # where each line starts in `text`
    content: list[bool]  # per line: part of the note itself (not frontmatter, the profile's title, Source Log…)

    def occurrences(self, terms: list[str]) -> dict[int, list[tuple[int, int]]]:
        """Line index -> [(term index, offset in `text`)] for every place a term starts a word."""
        found: dict[int, list[tuple[int, int]]] = {}
        for k, term in enumerate(terms):
            for pos in _find_term(self.text, term):
                found.setdefault(bisect_right(self.starts, pos) - 1, []).append((k, pos))
        return found


def _read_note(raw: str, stamp: tuple[int, int], file: str, slug: str, source: bool) -> _Note | None:
    raw = unicodedata.normalize("NFC", raw)
    meta, _ = split_frontmatter(raw)
    match = _FRONTMATTER_RE.match(raw)
    lines = raw.splitlines()
    body = len(raw[: match.start(2)].splitlines()) if match else 0
    if source:
        sid = _SOURCE_ID_RE.match(str(meta.get("id") or Path(file).name.split("-", 1)[0]).lower())
        if not sid:
            return None  # not a source list_sources() would show
        n = int(sid.group(1))
        source_id, title, kind = f"s{n}", str(meta.get("title") or Path(file).stem), str(meta.get("kind") or "text")
        date, name = str(meta.get("created") or ""), ""
        first, end = body, len(lines)
    else:
        n, source_id, title, kind = 0, None, None, None
        date, name = str(meta.get("updated") or meta.get("created") or ""), str(meta.get("name") or slug)
        # The profile itself starts after its title (# Name) and ends at the app-managed Source Log.
        first = body
        while first < len(lines) and not lines[first].strip():
            first += 1
        if first < len(lines) and lines[first].startswith("# "):
            first += 1
        end = next((i for i in range(first, len(lines)) if _SOURCE_LOG_RE.match(lines[i])), len(lines))
    content = [first <= i < end and not line.startswith(EMPTY_PROFILE_NOTE) for i, line in enumerate(lines)]
    folded = fold(raw).splitlines()
    if len(folded) != len(lines):  # folding keeps line breaks, so this shouldn't happen
        folded = [fold(line) for line in lines]
    starts, at = [], 0
    for line in folded:
        starts.append(at)
        at += len(line) + 1
    return _Note(stamp, file, source_id, n, title, kind, date, name, lines, "\n".join(folded), starts, content)


class _NotesIndex:
    """Every profile and source note, folded for searching and kept in memory.

    Each search walks the folders and re-reads only the files whose modification time or size changed since
    the last one, so edits made outside the app (Obsidian, an editor) count right away.
    """

    def __init__(self, store: Store):
        self.store = store
        self._notes: dict[str, _Note] = {}
        self._lock = threading.Lock()

    def people(self) -> list[tuple[str, str, list[_Note]]]:
        """(name, ref, [profile, sources by number]) for everyone and every organization, ordered by name."""
        with self._lock:
            fresh: dict[str, _Note] = {}
            out: list[tuple[str, str, list[_Note]]] = []
            folders: list[tuple[Store, str]] = []
            for db in (self.store.main, self.store.orgs):
                try:
                    with os.scandir(db.people_dir) as it:
                        folders += [(db, path) for path in sorted(
                            e.path for e in it if _SLUG_RE.match(e.name) and e.is_dir())]
                except OSError:
                    continue
            for db, folder in folders:
                slug = os.path.basename(folder)
                profile = self._note(os.path.join(folder, PROFILE_FILE), slug, False, fresh)
                if profile is None:
                    continue
                try:
                    with os.scandir(os.path.join(folder, SOURCES_DIR)) as it:
                        paths = [e.path for e in it if e.name.startswith("s") and e.name.endswith(".md") and e.is_file()]
                except OSError:
                    paths = []
                sources = [note for note in (self._note(p, slug, True, fresh) for p in paths) if note]
                out.append((profile.name, db.ref(slug), [profile, *sorted(sources, key=lambda note: note.n)]))
            self._notes = fresh  # forget deleted files
        out.sort(key=lambda person: person[0].lower())
        return out

    def _note(self, path: str, slug: str, source: bool, fresh: dict[str, _Note]) -> _Note | None:
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
            note = self._notes.get(path)
            if note is None or note.stamp != stamp:
                raw = Path(path).read_text(encoding="utf-8", errors="replace")
                note = _read_note(raw, stamp, Path(path).relative_to(self.store.root).as_posix(), slug, source)
        except OSError:
            return None
        if note is not None:
            fresh[path] = note
        return note


def _plain(line: str) -> str:
    """A Markdown line as plain text: no heading, quote or list markers, link targets, emphasis or code marks."""
    text = _MD_PREFIX_RE.sub("", line, count=1)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_WIKI_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MD_MARK_RE.sub("", text)
    return " ".join(text.split())


def _locate(text: str, terms: list[str]) -> tuple[str, list[tuple[int, int, int]]]:
    """Fold `text` and find where the terms start words in it: (folded text, [(term index, start, end)]), with
    start and end as code point offsets in `text`."""
    owner: list[int] = []
    pieces: list[str] = []
    for i, ch in enumerate(text):
        piece = _FOLD_TABLE[ord(ch)]
        pieces.append(piece)
        owner.extend([i] * len(piece))
    folded = "".join(pieces)
    spots = []
    for k, term in enumerate(terms):
        for pos in _find_term(folded, term):
            spots.append((k, owner[pos], owner[pos + len(term) - 1] + 1))
    return folded, spots


def _merge(ranges: list[list[int]]) -> list[list[int]]:
    """The ranges sorted, overlapping ones joined."""
    out: list[list[int]] = []
    for start, end in sorted(ranges):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def _rate(
    plain: str, folded: str, spots: list[tuple[int, int, int]], terms: list[str], typed: list[str | None]
) -> tuple[int, int]:
    """Score a line that has every word of the query, and say where its best match starts.

    Each word counts its best occurrence: capitalized like a name (+6), with the accents as typed (+8), whole
    rather than the start of a longer word (+3). The words in order as a phrase add 20; repeats up to 3.
    """
    best: dict[int, int] = {}
    anchor, top = 0, -1
    for k, start, end in spots:
        quality = 3 if end >= len(plain) or not plain[end].isalnum() else 0
        if plain[start].isupper():
            quality += 6
        if typed[k] and plain[start:end].lower() == typed[k]:
            quality += 8
        best[k] = max(best.get(k, 0), quality)
        if quality > top or (quality == top and start < anchor):
            anchor, top = start, quality
    score = 10 + sum(best.values()) + min(len(spots), 3)
    if len(terms) > 1 and " " + " ".join(terms) in " " + " ".join(_TERM_RE.findall(folded)):
        score += 20
    return score, anchor


def _cut(text: str, ranges: list[list[int]], anchor: int, width: int = SNIPPET_WIDTH) -> tuple[str, list[list[int]]]:
    """At most `width` characters of `text`, cut at spaces and marked with "…". A match further in than twice
    SNIPPET_LEAD starts the cut about SNIPPET_LEAD characters before it, so it shows within the two lines the
    quick search has room for, even on a phone."""
    start = 0
    if anchor > 2 * SNIPPET_LEAD:
        start = anchor - SNIPPET_LEAD
        space = text.find(" ", start, anchor)
        if space >= 0:
            start = space + 1
    end = min(len(text), start + width)
    if end < len(text):
        space = text.rfind(" ", anchor + 1, end)
        if space > start:
            end = space
    lead = "…" if start > 0 else ""
    shift = len(lead) - start
    kept = [[max(s, start) + shift, min(e, end) + shift] for s, e in ranges if e > start and s < end]
    return lead + text[start:end] + ("…" if end < len(text) else ""), kept
