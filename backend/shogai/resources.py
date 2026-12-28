"""Your resources: things worth keeping (a book, an article, a tool, a place…), each with your own Markdown note.

One file per resource, data/resources/<id>.md: ``name`` and ``url`` in the frontmatter, your note below it. The
advisor reads them (Shelf); no AI model rewrites them. Any .md file put in the folder by hand is a resource too;
without a ``name`` (or ``title``) in its frontmatter it goes by its file name. (data/library/resources.md is something
else: the list of academic works that library.py finds in people's notes.)

A resource can have the thing itself, a PDF or a Markdown file: data/resources/files/<id>.pdf or .md, kept as it was
uploaded; ``file`` in the note's frontmatter is the name it had. The text of a PDF is read on this computer (pypdf) and
kept in files/.text, so the advisor can search and quote it; a scan without a text layer has none.

A resource can belong to an organization (``org`` in its frontmatter, the id of orgs/<id>/): it is then one of that
organization's notes and documents, listed on its page too.

A note links to a resource, a person or an organization by name, as in Obsidian: ``[[Name]]``, ``[[Name|shown text]]``
or ``[[Name#Heading]]``. ``[[people/<id>]]``, ``[[orgs/<id>]]`` and ``[[resources/<id>]]`` tell apart those that share
a name. What is written about people and organizations links the same way. Renaming a resource updates the links to it
everywhere.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, BinaryIO, Container, Iterable, Iterator
from urllib.parse import quote, unquote

from .graph import PeopleIndex, written_by_user
from .properties import normalize_url
from .store import (HISTORY_KEEP, ORGS_DIR, InvalidValue, NotFound, Org, Person, Store, _find_term, _query,
                    atomic_write, fold, join_frontmatter, now_iso, slugify, split_frontmatter)

RESOURCES_DIR = "resources"
FOLDERS = {"person": "people", "org": ORGS_DIR, "resource": RESOURCES_DIR}  # what links and the app call their place
HISTORY_DIR = ".history"  # hidden: Obsidian and list() leave it out
FILES_DIR = "files"
TEXT_DIR = ".text"  # in FILES_DIR: the text read from each PDF
FILE_TYPES = {".pdf": ".pdf", ".md": ".md", ".markdown": ".md"}  # what can be uploaded -> how it is stored
MAX_FILE_MB = {".pdf": 100, ".md": 5}
PART_CHARS = 3000  # a Markdown file has no pages: it is read in parts of about this size
FILE_CHARS = 40_000  # of a file, handed to the advisor at a time
MAX_SHOWN_CHARS = 200_000  # of a Markdown file, shown on its resource's page
PAGES_PER_FILE = 3  # in one search
MAX_NAME = 200
EXCERPT_CHARS = 220
URL_KEYS = ("url", "link", "source")  # where an imported note may keep its link (Obsidian's web clipper: source)

_LINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(\\?\|[^\[\]\n]*)?\]\]")
_CODE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)|`[^`\n]+`", re.M | re.S)
_MDLINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_FIXED_RE = re.compile(r"^#.*|\[\[[^\[\]\n]*\]\]|\[[^\[\]\n]*\]\([^()\n]*\)", re.M)  # headings, and links there are
_MARKUP_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s?|[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)|[*`~]+", re.M)


def _web(value: Any) -> str | None:
    """A web address (https:// added when it has no scheme), or None for anything else."""
    url = normalize_url(value) if isinstance(value, str) else None
    return url if url and re.match(r"https?://[^\s/]+\S*$", url, re.I) else None


def _exact(name: str) -> str:
    """Names are the same when they differ only in case and spacing; accents count (Hà is not Hạ)."""
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


def _blank(m: re.Match[str]) -> str:
    return " " * len(m.group())  # as long, so positions in the text stay the same


def wiki_links(text: str) -> Iterator[re.Match[str]]:
    """The [[links]] of a note, those inside code left out. Group 1 is the target, group 2 `|shown text`."""
    if "[[" not in text:
        return iter(())
    return _LINK_RE.finditer(_CODE_RE.sub(_blank, text))


def _readings(target: str) -> Iterator[tuple[str, str]]:
    """(name, "#heading" or "") of a target, the longest name first: a name may contain "#" ("C# in Depth#Part 1")."""
    yield target.strip(), ""
    for m in reversed(list(re.finditer("#", target))):
        yield target[: m.start()].strip(), target[m.start():].rstrip()


def _shown(link: re.Match[str]) -> str:
    """The text a [[link]] asks to show, or ""."""
    return (link.group(2) or "").lstrip("\\|").strip()


def unlinked(text: str) -> str:
    """A text without the brackets of its [[links]], for what is shown as plain text (a title, a summary)."""
    return _LINK_RE.sub(lambda m: _shown(m) or m.group(1), text)


def keep_links(old: str, new: str, only: Container[str] | None = None) -> str:
    """``new`` is ``old`` rewritten by an AI model, which is told to keep the user's [[links]]. Where it has only the
    name left of one, make that a link again. ``only``: the targets this is for, when not all."""
    kept = {m.group(1).strip() for m in wiki_links(new)}
    for m in wiki_links(old):
        target = m.group(1).strip()
        if target in kept or (only is not None and target not in only):
            continue
        kept.add(target)
        text = _FIXED_RE.sub(_blank, _CODE_RE.sub(_blank, new))
        for name, link in ((target, f"[[{target}]]"), (_shown(m), m.group())):
            if name and (hit := re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text)):
                new = new[: hit.start()] + link + new[hit.end():]
                break
    return new


def excerpt(markdown: str, limit: int = EXCERPT_CHARS) -> str:
    """The start of a note as plain text, for lists."""
    text = " ".join(_MARKUP_RE.sub("", _MDLINK_RE.sub(r"\1", unlinked(markdown[:4000]))).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


@dataclass(frozen=True)
class Ref:
    """What a link points at."""

    kind: str  # "person" | "org" | "resource"
    slug: str
    name: str

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "slug": self.slug, "name": self.name}

    def link(self, text: str) -> str:
        """A Markdown link to its page in the app."""
        label = re.sub(r"[\[\]]", " ", text).strip()
        return f"[{label}](/{FOLDERS[self.kind]}/{quote(self.slug, safe='')})"


def ref_to(subject: Person) -> Ref:
    """The ref of a person or an organization."""
    return Ref(subject.kind, subject.slug, subject.name)


def _pdf_text(path: Path) -> str:
    """The text of a PDF, its pages separated by form feeds. "" when it can't be read (damaged, or a password)."""
    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it warns about every oddity of a file
    pages = []
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            reader.decrypt("")  # many "protected" PDFs open without a password
        for page in reader.pages:
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - one odd page doesn't cost the others
                text = ""
            text = unicodedata.normalize("NFC", text).replace("\f", "\n").replace("\0", "")
            pages.append(text.encode("utf-8", "replace").decode("utf-8"))  # lone surrogates can't be written
    except Exception:  # noqa: BLE001 - pypdf raises many kinds for a damaged file
        return ""
    return "\f".join(pages)


@dataclass(frozen=True)
class ResourceFile:
    """The PDF or Markdown file of a resource."""

    path: Path
    name: str  # what it was called when it was uploaded

    @property
    def kind(self) -> str:
        return self.path.suffix[1:]  # "pdf" | "md"

    @property
    def unit(self) -> str:
        return "page" if self.kind == "pdf" else "part"

    def text(self) -> str:
        """All its text; a PDF's is read once and kept until the file changes."""
        if self.kind == "md":
            return self.path.read_text(encoding="utf-8", errors="replace").removeprefix("\ufeff")
        stat = self.path.stat()
        stamp = f"{stat.st_mtime_ns} {stat.st_size}"
        kept = _text_path(self.path)
        if kept.is_file():
            first, _, text = kept.read_bytes().decode("utf-8", "replace").partition("\n")
            if first == stamp:
                return text
        text = _pdf_text(self.path)
        atomic_write(kept, f"{stamp}\n{text}")
        return text

    def pages(self) -> list[str]:
        """The text page by page (a Markdown file: part by part)."""
        text = self.text()
        if self.kind == "pdf":
            return text.split("\f")
        parts, size = [""], 0
        for line in text.splitlines(keepends=True):
            for i in range(0, len(line), PART_CHARS):
                piece = line[i: i + PART_CHARS]
                if size and size + len(piece) > PART_CHARS:
                    parts.append("")
                    size = 0
                parts[-1] += piece
                size += len(piece)
        return parts

    def read(self, page: int = 1, limit: int = FILE_CHARS) -> dict[str, Any]:
        """Its text from a page on, as far as `limit` characters go, for the advisor."""
        pages = self.pages()
        if not any(p.strip() for p in pages):
            return {"name": self.name, "note": "No text could be read from this file (perhaps a scan)."}
        n = min(max(page, 1), len(pages))
        out: list[str] = []
        used = 0
        while n <= len(pages):
            text = pages[n - 1].strip()
            if out and used + len(text) > limit:
                break
            if text:
                out.append(f"[{self.unit} {n}]\n{text if len(text) <= limit else text[:limit].rstrip() + '…'}")
                used += len(text)
            n += 1
        result = {"name": self.name, f"{self.unit}s": len(pages), "text": "\n\n".join(out)}
        if n <= len(pages):
            result["more"] = (f"It goes on: get_resource with page={n} reads on from {self.unit} {n}; search_notes finds "
                              f"the {self.unit}s that mention something.")
        return result

    def to_detail(self) -> dict[str, Any]:
        text = self.text()
        readable = bool(text.replace("\f", "").strip())
        shown = text[:MAX_SHOWN_CHARS] if self.kind == "md" else None
        return {"name": self.name, "kind": self.kind, "size": self.path.stat().st_size, "readable": readable,
                "pages": text.count("\f") + 1 if self.kind == "pdf" and readable else None,
                "markdown": shown, "cut": shown is not None and len(shown) < len(text)}


def _text_path(file: Path) -> Path:
    return file.parent / TEXT_DIR / f"{file.stem}.txt"


def _best_line(lines: list[str], terms: list[str]) -> tuple[set[str], int, int]:
    """(the terms found, the score of the line with most of them, that line's index)."""
    seen: set[str] = set()
    best, at = 0, 0
    for i, line in enumerate(lines):
        text = fold(line)
        counts = {t: n for t in terms if (n := sum(1 for _ in _find_term(text, t)))}
        seen |= counts.keys()
        if (score := len(counts) * 10 + sum(counts.values())) > best:
            best, at = score, i
    return seen, best, at


def _around(lines: list[str], at: int, terms: list[str]) -> str:
    """A line with its neighbours as plain text; a long line from just before the first term on."""
    line, text = lines[at], fold(lines[at])
    first = min((i for t in terms for i in _find_term(text, t)), default=0)
    if first > 200 and len(text) == len(line):
        return "…" + excerpt(line[first - 120:].partition(" ")[2], 400)
    return excerpt("\n".join(lines[max(0, at - 1): at + 2]), 400)


@dataclass
class Resource:
    slug: str  # the file's name without .md; it stays when the resource is renamed
    name: str
    url: str | None = None
    created: str = ""
    updated: str = ""
    body: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    file: ResourceFile | None = None

    @property
    def ref(self) -> Ref:
        return Ref("resource", self.slug, self.name)

    @property
    def link(self) -> str:
        """A Markdown link to its page in the app, as the advisor writes it."""
        return self.ref.link(self.name)

    @property
    def org(self) -> str | None:
        """The id of the organization it belongs to."""
        org = self.meta.get("org")
        return org if isinstance(org, str) and org else None

    def to_summary(self) -> dict[str, Any]:
        return {"slug": self.slug, "name": self.name, "url": self.url, "org": self.org, "created": self.created,
                "updated": self.updated, "excerpt": excerpt(self.body),
                "file": {"name": self.file.name, "kind": self.file.kind} if self.file else None}


class LinkIndex:
    """Resolve the target of a [[link]] to a person, an organization or a resource.

    The name as written wins: a person's name, then an organization's, then a resource's, then a nickname (or another
    name of an organization). Failing that, accents and ids are forgiven. A name that several people share points at
    none of them (`ambiguous`).
    """

    def __init__(self, people: Iterable[Person], resources: Iterable[Resource], orgs: Iterable[Org] = ()):
        people, resources, orgs = list(people), list(resources), list(orgs)
        self._people = PeopleIndex(people)
        self._by_id = {(FOLDERS[s.kind], s.slug): ref_to(s) for s in (*people, *orgs)}
        self._by_id |= {(RESOURCES_DIR, r.slug): r.ref for r in resources}
        names: dict[str, dict[str, set[Ref]]] = {kind: {} for kind in FOLDERS}
        nicknames: dict[str, set[Ref]] = {}
        self._folded: dict[str, set[Ref]] = {}  # without accents; PeopleIndex does this for people
        for ref in self._by_id.values():
            names[ref.kind].setdefault(_exact(ref.name), set()).add(ref)
            if ref.kind != "person":
                self._folded.setdefault(fold(_exact(ref.name)), set()).add(ref)
        for s in (*people, *orgs):
            for alias in s.aliases:
                nicknames.setdefault(_exact(alias), set()).add(ref_to(s))
        self._tiers = (*names.values(), nicknames)

    def resolve(self, target: str) -> tuple[Ref | None, bool]:
        """(what it points at or None, whether that is because several share the name)."""
        for name, _ in _readings(target):
            if name:
                ref, ambiguous = self.resolve_name(name)
                if ref or ambiguous:
                    return ref, ambiguous
        return None, False

    def leads_to(self, target: str, kind: str, slug: str) -> bool:
        ref, _ = self.resolve(target)
        return ref is not None and (ref.kind, ref.slug) == (kind, slug)

    def resolve_name(self, text: str) -> tuple[Ref | None, bool]:
        parts = [p.strip() for p in text.removesuffix(".md").split("/") if p.strip()]
        if len(parts) > 2 and parts[-1].lower() == "profile":  # people/<id>/profile.md
            parts.pop()
        if len(parts) > 1 and (ref := self._by_id.get((parts[-2], parts[-1]))):
            return ref, False
        for name in dict.fromkeys((text, parts[-1] if parts else text)):  # "folder/Name" is how Obsidian writes some
            for tier in self._tiers:
                if hits := tier.get(_exact(name)):
                    return (next(iter(hits)), False) if len(hits) == 1 else (None, True)
            if slug := self._people.resolve(name):
                return self._by_id["people", slug], False
            if ref := self._by_id.get((ORGS_DIR, name)) or self._by_id.get((RESOURCES_DIR, name)):
                return ref, False
            if len(hits := self._folded.get(fold(_exact(name)), ())) == 1:
                return next(iter(hits)), False
        return None, False

    def link_to(self, ref: Ref) -> tuple[str, str]:
        """(target, text to show or "") of a link that points at `ref`: its name, or its id if the name won't do."""
        if self.resolve(ref.name)[0] == ref:
            return ref.name, ""
        return f"{FOLDERS[ref.kind]}/{ref.slug}", ref.name


class Resources:
    def __init__(self, store: Store):
        self.store = store.main
        self.dir = store.root / RESOURCES_DIR
        self.files = self.dir / FILES_DIR
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- reading
    def _path(self, slug: str) -> Path:
        path = self.dir / f"{slug}.md"
        if not slug or slug.startswith(".") or re.search(r"[/\\\x00]", slug) or not path.is_file():
            raise NotFound("No such resource. It may have been deleted or its file renamed.")
        return path

    def _read(self, path: Path) -> Resource:
        meta, body = split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        name = " ".join(str(meta.get("name") or meta.get("title") or path.stem).split())
        changed = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat()
        return Resource(slug=path.stem, name=name, url=_web(meta.get("url")), created=str(meta.get("created") or ""),
                        updated=str(meta.get("updated") or changed), body=body.strip(), meta=meta,
                        file=self._file(path.stem, meta))

    def _file(self, slug: str, meta: dict[str, Any]) -> ResourceFile | None:
        for suffix in dict.fromkeys(FILE_TYPES.values()):
            path = self.files / f"{slug}{suffix}"
            if path.is_file():
                name = meta.get("file")
                known = isinstance(name, str) and FILE_TYPES.get(Path(name).suffix.lower()) == suffix
                return ResourceFile(path, name if known else path.name)
        return None

    def file(self, slug: str) -> ResourceFile:
        """The resource's PDF or Markdown file."""
        file = self._read(self._path(slug)).file
        if not file:
            raise NotFound("This resource has no file.")
        return file

    def list(self) -> list[Resource]:
        """Every resource, the last edited first."""
        paths = [p for p in self.dir.glob("*.md") if p.is_file() and not p.name.startswith(".")]
        found = sorted((self._read(p) for p in paths), key=lambda r: r.name.casefold())
        return sorted(found, key=lambda r: r.updated, reverse=True)

    def view(self, slug: str) -> dict[str, Any]:
        """One resource with its note, where the note's [[links]] go, and what links to it: the notes of other
        resources, and what is written about people and organizations."""
        resource, shelf = self._read(self._path(slug)), Shelf(self.store)
        file = resource.file.to_detail() if resource.file else None
        if file:
            file["links"] = shelf.links(file["markdown"] or "")
        return {**resource.to_summary(), "markdown": resource.body, "links": shelf.links(resource.body),
                "backlinks": [ref.to_dict() for ref in shelf.backlinks(resource.ref)], "file": file}

    def links(self, text: str) -> list[dict[str, Any]]:
        """Where the [[links]] of a text lead (a profile, an intention, a source note)."""
        return Shelf(self.store).links(text) if "[[" in text else []

    # ---------------------------------------------------------------- writing
    def link_notes(self, db: Store, slug: str) -> list[str]:
        """Add what the user's notes about a person or an organization (in `db`) link to, and its profile doesn't, to
        the profile's References. The AI model that merges the notes into the profile is told to keep links, but may
        drop one. Returns the names. (graph.link_people does this for the links between people.)"""
        subject = db.get(slug)
        notes = "\n\n".join(written_by_user(db, subject))
        if "[[" not in notes:
            return []
        index = Shelf(self.store).index
        skipped = ref_to(subject)

        def linked(text: str) -> dict[Ref, None]:
            refs = (index.resolve(m.group(1))[0] for m in wiki_links(text))
            return {ref: None for ref in refs
                    if ref and ref != skipped and not ref.kind == subject.kind == "person"}

        there = linked(subject.body)
        new = [ref for ref in linked(notes) if ref not in there]
        if new:
            db.append_references(slug, ["- [[" + "|".join(filter(None, index.link_to(ref))) + "]]" for ref in new])
        return [ref.name for ref in new]

    def _belongs(self, meta: dict[str, Any], org: str | None) -> dict[str, Any]:
        """A resource's frontmatter with the organization it belongs to: None leaves it as it is, "" is none."""
        if org is None:
            return meta
        if org and not self.store.orgs.exists(org):
            raise InvalidValue("That organization isn't here any more. Reload the page.")
        return {**{k: v for k, v in meta.items() if k != "org"}, **({"org": org} if org else {})}

    def _check(self, name: str, url: str | None, own: str | None = None) -> tuple[str, str | None]:
        name = " ".join(unicodedata.normalize("NFC", name or "").split())
        if not name:
            raise InvalidValue("Give the resource a name.")
        if len(name) > MAX_NAME:
            raise InvalidValue(f"A resource's name can be at most {MAX_NAME} characters long.")
        if re.search(r"[\[\]|]", name):
            raise InvalidValue("A resource's name can't contain [, ] or |: no [[link]] could point at it.")
        if any(r.slug != own and _exact(r.name) == _exact(name) for r in self.list()):
            raise InvalidValue(f"You already have a resource called “{name}”. Links find it by its name, so pick another.")
        link = _web(url or "")
        if (url or "").strip() and not link:
            raise InvalidValue("The link must be a web address, e.g. https://example.com.")
        return name, link

    @staticmethod
    def _split(markdown: str) -> tuple[dict[str, Any], str]:
        """A note's own frontmatter (an imported file has some) and its text."""
        text = (markdown or "").replace("\r\n", "\n").removeprefix("\ufeff")
        meta, body = split_frontmatter(text)
        return (meta, body) if meta else ({}, text)  # a note may also just start with a --- line: keep all of it

    def create(self, name: str, url: str | None = None, markdown: str = "", org: str | None = None) -> str:
        """Add a resource and return its id. The rest of an imported note's frontmatter (tags…) is kept."""
        meta, body = self._split(markdown)
        if not (url or "").strip():
            given = (meta.get(k) for k in URL_KEYS)
            url = next((v for v in given if isinstance(v, str) and re.match(r"https?://", v) and _web(v)), None)
        meta = self._belongs(meta, org)
        with self._lock:
            name, url = self._check(name, url)
            base = slugify(name) or "resource"
            slug, i = base, 2
            while (self.dir / f"{slug}.md").exists() or self._file(slug, {}):
                slug, i = f"{base}-{i}", i + 1
            self._write(slug, name, url, {**meta, "created": meta.get("created") or now_iso()}, body)
        return slug

    def update(self, slug: str, name: str, url: str | None, markdown: str, org: str | None = None) -> str:
        """Save a resource; the version it replaces goes to resources/.history."""
        with self._lock:
            old = self._read(self._path(slug))
            name, url = self._check(name, url, own=slug)
            added, body = self._split(markdown)
            meta = {**old.meta, **added, **({"file": old.meta["file"]} if "file" in old.meta else {})}
            meta = self._belongs(meta, org)
            if (name, url, body.strip(), meta) == (old.name, old.url, old.body, old.meta):
                return slug
            before = Shelf(self.store).index
            self._backup(slug)
            self._write(slug, name, url, meta, body)
            if name != old.name:
                self._relink(slug, before)
        return slug

    def delete(self, slug: str) -> Path:
        """Move a resource and its file to the trash. Links to it stay in the other notes, and show as missing."""
        with self._lock:
            path = self._path(slug)
            self._discard_file(slug)
            trash = self.store.trash_dir / RESOURCES_DIR
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{path.name}"
            shutil.move(str(path), str(target))
            return target

    def attach(self, slug: str, filename: str, upload: BinaryIO) -> None:
        """Keep a PDF or Markdown file with a resource. The file it had goes to the trash."""
        name = "".join(c for c in Path((filename or "").replace("\\", "/")).name if c.isprintable())
        name = unicodedata.normalize("NFC", name)
        suffix = FILE_TYPES.get(Path(name).suffix.lower())
        if not suffix:
            raise InvalidValue("A resource's file must be a PDF or a Markdown (.md) file.")
        self._path(slug)
        self.files.mkdir(parents=True, exist_ok=True)
        part = self.files / f".{uuid.uuid4().hex[:8]}.part"
        try:
            size, zeros, head = 0, False, b""
            with part.open("wb") as out:
                while chunk := upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_FILE_MB[suffix] * 1024 * 1024:
                        raise InvalidValue(f"{name} is larger than {MAX_FILE_MB[suffix]} MB.")
                    head, zeros = head or chunk[:1024], zeros or b"\0" in chunk
                    out.write(chunk)
            if not size:
                raise InvalidValue(f"{name} is empty.")
            if suffix == ".pdf" and b"%PDF-" not in head:
                raise InvalidValue(f"{name} is not a PDF.")
            if suffix == ".md" and zeros:
                raise InvalidValue(f"{name} is not a text file.")
            with self._lock:
                resource = self._read(self._path(slug))
                self._discard_file(slug)
                os.replace(part, self.files / f"{slug}{suffix}")
                self._write(slug, resource.name, resource.url, {**resource.meta, "file": name}, resource.body)
        finally:
            part.unlink(missing_ok=True)
        self.file(slug).text()  # read a PDF now rather than in the first search

    def detach(self, slug: str) -> None:
        """Move a resource's file to the trash and keep the resource."""
        with self._lock:
            resource = self._read(self._path(slug))
            if not resource.file:
                raise NotFound("This resource has no file.")
            self._discard_file(slug)
            meta = {k: v for k, v in resource.meta.items() if k != "file"}
            self._write(slug, resource.name, resource.url, meta, resource.body)

    def _discard_file(self, slug: str) -> None:
        while file := self._file(slug, {}):
            trash = self.store.trash_dir / RESOURCES_DIR / FILES_DIR
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(file.path), str(trash / f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{file.path.name}"))
            _text_path(file.path).unlink(missing_ok=True)

    def _write(self, slug: str, name: str, url: str | None, meta: dict[str, Any], body: str) -> None:
        first = {"name": name, "url": url, "created": meta.get("created") or now_iso(), "updated": now_iso()}
        rest = {k: v for k, v in meta.items() if k not in first}
        atomic_write(self.dir / f"{slug}.md", join_frontmatter({**first, **rest}, body))

    def _backup(self, slug: str) -> None:
        folder = self.dir / HISTORY_DIR / slug
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        atomic_write(folder / f"{stamp}.md", self._path(slug).read_text(encoding="utf-8", errors="replace"))
        for stale in sorted(folder.glob("*.md"))[:-HISTORY_KEEP]:
            stale.unlink(missing_ok=True)

    def _relink(self, slug: str, before: LinkIndex) -> None:
        """After a rename: point the links that led to this resource by its old name at the new one, in the notes of
        resources and in what is written about people and organizations."""
        shelf = Shelf(self.store)
        everything, after = shelf.resources, shelf.index
        ref = next(r.ref for r in everything if r.slug == slug)
        target, shown = after.link_to(ref)

        def relinked(text: str) -> str:
            out, end = [], 0
            for m in wiki_links(text):
                old = m.group(1)
                if not before.leads_to(old, "resource", slug) or after.leads_to(old, "resource", slug):
                    continue
                # The longest name that led here; what follows it is the heading.
                heading = next(h for name, h in _readings(old) if name and before.resolve_name(name)[0])
                label = text[m.start(2): m.end(2)] if m.group(2) else f"|{shown}" if shown else ""
                out += [text[end: m.start()], f"[[{target}{heading}{label}]]"]
                end = m.end()
            return "".join(out) + text[end:]

        for resource in everything:
            text = relinked(resource.body)
            if text != resource.body:
                if resource.slug != slug:
                    self._backup(resource.slug)
                # Only its links changed, so it keeps its `updated` date.
                atomic_write(self.dir / f"{resource.slug}.md", join_frontmatter(resource.meta, text))
        self.store.rewrite_texts(relinked)
        self.store.orgs.rewrite_texts(relinked)


class Shelf:
    """All resources with their links worked out, and the people and organizations those lead to. Made anew for each
    page, question or lookup."""

    def __init__(self, store: Store):
        self.store = store.main
        self.resources = Resources(store).list()  # the last edited first

    @cached_property
    def people(self) -> list[Person]:
        return self.store.list_people()

    @cached_property
    def orgs(self) -> list[Org]:
        return self.store.orgs.list_orgs()

    @cached_property
    def circle(self) -> PeopleIndex:
        return PeopleIndex(self.people)

    @cached_property
    def index(self) -> LinkIndex:
        return LinkIndex(self.people, self.resources, self.orgs)

    def links(self, text: str) -> list[dict[str, Any]]:
        """Where each [[link]] of a text leads."""
        links = []
        for target in dict.fromkeys(m.group(1).strip() for m in wiki_links(text) if m.group(1).strip()):
            ref, ambiguous = self.index.resolve(target)
            links.append({"target": target, "to": ref.to_dict() if ref else None, "ambiguous": ambiguous})
        return links

    def backlinks(self, to: Ref) -> list[Ref]:
        """What links to it: the notes of resources, and what is written about people and organizations."""
        texts = [(r.ref, r.body) for r in self.resources]
        texts += [(ref_to(s), f"{s.body}\n{s.intention}") for s in (*self.people, *self.orgs)]
        return [ref for ref, text in texts
                if ref != to and any(self.index.leads_to(m.group(1), to.kind, to.slug) for m in wiki_links(text))]

    def find(self, ref: str) -> Resource | None:
        """The resource a model means by a link, an id, a name, or part of a name that only one has."""
        ref = ref.strip().strip("[]").partition("|")[0].strip()
        if ref.lstrip("/").startswith("resources/"):
            ref = unquote(ref.lstrip("/").removeprefix("resources/"))
        if not ref:
            return None
        folded = fold(_exact(ref))
        for same in (lambda r: r.slug == ref, lambda r: _exact(r.name) == _exact(ref),
                     lambda r: fold(_exact(r.name)) == folded, lambda r: folded in fold(_exact(r.name))):
            if len(hits := [r for r in self.resources if same(r)]) == 1:
                return hits[0]
        return None

    def expand(self, text: str) -> str:
        """A text with its [[links]] as ordinary Markdown links, so who is meant is clear and can be linked to."""
        out, end = [], 0
        for m in wiki_links(text):
            ref, _ = self.index.resolve(m.group(1))
            by_id = m.group(1).startswith(tuple(f"{folder}/" for folder in FOLDERS.values()))
            shown = _shown(m) or (ref.name if ref and by_id else m.group(1).strip())
            out += [text[end: m.start()], ref.link(shown) if ref else shown]
            end = m.end()
        return "".join(out) + text[end:]

    def mentions(self, about: str) -> list[tuple[Resource, str]]:
        """The resources about a person or an organization (Store.ref): those whose notes link to it, each with the
        first line that does (as plain text), after an organization's own, each with how it starts."""
        db, slug = self.store.locate(about)
        own = [r for r in self.resources if db.kind == "org" and r.org == slug]
        found = [(r, excerpt(r.body)) for r in own]
        for r in self.resources:
            link = next((m for m in wiki_links(r.body) if self.index.leads_to(m.group(1), db.kind, slug)), None)
            if link and r not in own:
                after = r.body.find("\n", link.end())
                line = r.body[r.body.rfind("\n", 0, link.start()) + 1: after if after >= 0 else None]
                found.append((r, excerpt(line)))
        return found

    def search(self, query: str, limit: int, about: Iterable[str] = ()) -> list[dict[str, str]]:
        """Where the resources mention words of the query, in your notes and in the files (with the page): those with
        more of the words first, and your notes before files. With `about` (people, organizations), only the notes
        about one of them."""
        terms, _ = _query(query)
        among = {r.slug for ref in about for r, _ in self.mentions(ref)} if about else None
        hits = []
        for r in self.resources:
            if among is not None and r.slug not in among:
                continue
            lines = r.body.splitlines()
            seen, best, at = _best_line([r.name, *lines], terms)
            if seen:
                snippet = _around(lines, at - 1, terms) if at else excerpt(r.body, 400)
                hits.append(((len(seen), 1, best), {"resource": r.link, "snippet": snippet}))
            if r.file and among is None:
                hits += self._search_file(r, r.file, terms)
        hits.sort(key=lambda h: h[0], reverse=True)
        return [hit for _, hit in hits[:limit]]

    @staticmethod
    def _search_file(r: Resource, file: ResourceFile, terms: list[str]) -> list[tuple[tuple[int, int, int], dict]]:
        hits = []
        for n, page in enumerate(file.pages(), 1):
            folded = fold(page)
            if any(t in folded for t in terms):
                lines = page.splitlines()
                seen, best, at = _best_line(lines, terms)
                if seen:
                    hits.append(((len(seen), 0, best), {"resource": r.link, "file": file.name, file.unit: n,
                                                        "snippet": _around(lines, at, terms)}))
        return sorted(hits, key=lambda h: h[0], reverse=True)[:PAGES_PER_FILE]
