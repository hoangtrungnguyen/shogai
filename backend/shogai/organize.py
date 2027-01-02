"""Sort a folder of loose files into Shōgai's layout: one folder per person.

The AI model answers one question, whom each file is about, from the paths and the first lines of the text files. It
sees no photo, recording or PDF, and writes nothing. This module then does the rest, the same way every time:

1. ``check`` keeps an answer only when the file's own path or text names that person, and nobody else as well as they
   do. Everything else is left out, with the reason: an unknown or ambiguous file never lands in someone's folder.
2. ``file_person`` creates the person's folder, copies their files into media/, keeps each note as a source, word for
   word, and fills in the contact details written in the notes.

What the files say about someone is not read here (no observations, no links between people): "Rebuild profile" does
that afterwards. The folder itself is only ever read.

`python -m shogai organize FOLDER NEW_FOLDER` makes a data folder of its own, for `import`; the app's Consume page adds
to the people already there.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Iterable, NamedTuple

from . import local_llm
from .config import Settings
from .datafolder import IGNORED, DataFolderError, _digest, _inside, _need_space, _stamp
from .gemini import GeminiService
from .ingest import IngestError, detect_kind
from .prompts import FOLDER_SYSTEM, FOLDER_TASK
from .properties import extract_from_note
from .schemas import FolderSorting
from .store import MAX_ALIAS_LENGTH, MAX_ALIASES, Person, Store, atomic_write, clean_aliases, fold, split_frontmatter

HEAD_CHARS = 2_000  # of each text file, for the AI model and for the check
LOCAL_HEAD_CHARS = 600
MAX_FILES = 5_000
BATCH_FILES = 100  # files per question
BATCH_CHARS = 40_000
LOCAL_BATCH_FILES = local_llm.MAX_LIST_ITEMS  # the local model's lists are capped at this
NOTE_TYPES = {".txt", ".md", ".markdown"}  # kept as source notes too; other files only in media/
MAX_NOTE_CHARS = 200_000
MAX_NAME_CHARS = 120
REPORT_FILE = "organize-report.md"

_DATA_FOLDER_RE = re.compile(r"(|.*?/)(?:people|orgs)/[^/]+/profile\.md")  # group 1: the data folder itself


class OrganizeError(IngestError):
    """A folder that can't be sorted (HTTP 400)."""


@dataclass
class Entry:
    path: str  # with the picked folder's own name first: "Friends/Lan Anh/trip.txt"
    size: int = 1
    head: str = ""  # how a text file begins


@dataclass
class LeftOut:
    path: str
    reason: str


@dataclass
class PlannedPerson:
    name: str
    relationship: str = ""
    aliases: list[str] = field(default_factory=list)
    slug: str | None = None  # someone already in Shōgai
    files: list[str] = field(default_factory=list)


@dataclass
class Plan:
    people: list[PlannedPerson]
    left_out: list[LeftOut]
    skipped: list[LeftOut] = field(default_factory=list)  # Shōgai data folders in the picked one: not read at all


# --------------------------------------------------------------------- names
class Word(NamedTuple):
    folded: str  # without accents
    typed: str  # as written, lowercase


class Words(list[Word]):
    @cached_property
    def at(self) -> dict[str, list[int]]:
        """Where each word is, so that a long text is not read again for every name."""
        out: dict[str, list[int]] = {}
        for i, word in enumerate(self):
            out.setdefault(word.folded, []).append(i)
        return out


_WORD_RE = re.compile(r"[^\W\d_]+|\d+")
_SPACELESS = ("CJK", "IDEOGRAPHIC", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR")


def _spaceless(text: str) -> bool:
    """Whether it is in a script written without spaces between words."""
    return unicodedata.name(text[0], "").startswith(_SPACELESS)


def words(text: str) -> Words:
    """The words of a name, a path or a text. In a script without spaces every character is one."""
    out = Words()
    for word in _WORD_RE.findall(unicodedata.normalize("NFC", text or "")):
        parts = list(word) if any(_spaceless(ch) for ch in word) else [word]
        out += [Word(fold(part), part.lower()) for part in parts]
    return out


def _path_words(path: str) -> list[Words]:
    """The words of each folder in a path and of the file's name, and again with joined names taken apart (LanAnh.jpg)."""
    stem = os.path.splitext(unicodedata.normalize("NFC", path))[0]
    apart = "".join(f" {ch}" if ch.isupper() and before.islower() else ch for before, ch in zip(" " + stem, stem))
    return [words(part) for part in dict.fromkeys([*stem.split("/"), *apart.split("/")])]


def _same(a: Word, b: Word) -> bool:
    """Hà is ha, as file names often drop accents, but it is not Hạ."""
    return a.folded == b.folded and (a.typed == b.typed or a.typed == a.folded or b.typed == b.folded)


def _contains(text: Words, name: list[Word]) -> bool:
    n = len(name)
    return n > 0 and any(i + n <= len(text) and all(map(_same, name, text[i:i + n]))
                         for i in text.at.get(name[0].folded, ()))


@dataclass
class _Subject:
    name: str
    slug: str | None = None
    aliases: list[str] = field(default_factory=list)
    relationship: str = ""

    def __post_init__(self) -> None:
        self.words = words(self.name)
        self.other_names = [words(alias) for alias in self.aliases]
        # Lan Anh for Nguyễn Lan Anh. One word is too little to tell people apart.
        self.short_names = [Words(self.words[i:]) for i in range(1, len(self.words) - 1)
                            if not any(_spaceless(word.typed) for word in self.words[i:])]

    def add_alias(self, alias: str) -> None:
        self.aliases.append(alias)
        self.other_names.append(words(alias))

    def called(self, name: Words) -> bool:
        return any(len(own) == len(name) and all(map(_same, own, name)) for own in [self.words, *self.other_names])

    def shortened_to(self, name: Words) -> bool:
        return any(len(own) == len(name) and all(map(_same, own, name)) for own in self.short_names)

    def named_in(self, texts: Iterable[Words], turned: bool = False) -> Words | None:
        """The longest of their names in one of these texts. `turned`: also Minh Trần for Trần Minh."""
        names = [self.words, *self.other_names, *self.short_names]
        if turned and len(self.words) > 1:
            names += [Words([*self.words[1:], self.words[0]]), Words([self.words[-1], *self.words[:-1]])]
        found = [name for name in names if any(_contains(text, name) for text in texts)]
        return max(found, key=len, default=None)


def _resolve(name: str, subjects: list[_Subject]) -> tuple[_Subject | None, str]:
    """The person a name means: one of `subjects`, a new one (added to them), or nobody, with the reason."""
    wanted = words(name)
    if not wanted or len(name) > MAX_NAME_CHARS:
        return None, "nobody is named in it"
    exact = [s for s in subjects if s.called(wanted)]
    if len(exact) == 1:
        return exact[0], ""
    longer = [s for s in subjects if len(s.words) > len(wanted) and _contains(s.words, wanted)]
    if not exact and len(longer) == 1 and longer[0].shortened_to(wanted):
        return longer[0], ""
    if exact or longer:
        could = " or ".join(dict.fromkeys(s.name for s in (exact or longer)[:3]))
        return None, f"“{name}” could be {could}" if longer and not exact else f"several people are called “{name}”"
    subjects.append(_Subject(name))
    return subjects[-1], ""


# ---------------------------------------------------------------------- plan
def _readable(entry: Entry) -> str | None:
    """Why Shōgai can't keep this file, or None."""
    if not entry.size:
        return "the file is empty"
    try:
        detect_kind(entry.path)
    except IngestError:
        return "Shōgai can't read this type of file"
    return None


def check(entries: list[Entry], answers: list[tuple[Entry, str, str]], people: dict[str, tuple[str, list[str]]],
          known: list[Person]) -> Plan:
    """Turn the AI model's answers, (file, person, reason), into a plan, keeping only what the files themselves show.
    `people`: the relationship and nicknames it gave for a name."""
    subjects = [_Subject(p.name, p.slug, list(p.aliases), p.relationship) for p in known]
    # Longest names first, so that "Lan Anh" finds "Nguyễn Lan Anh"; and accented before plain ones, whose spelling wins.
    names = sorted({name for _, name, _ in answers if name},
                   key=lambda n: (-len(words(n)), all(w.folded == w.typed for w in words(n)), n))
    meant = {name: _resolve(name, subjects) for name in names}

    texts = {e.path: words(e.head) for e in entries}
    paths = {e.path: _path_words(e.path) for e in entries}
    said: dict[int, list[Entry]] = {}  # the files the model gave each subject
    for entry, name, _ in answers:
        if name and (subject := meant[name][0]):
            said.setdefault(id(subject), []).append(entry)
    relationships: dict[int, list[str]] = {}
    for name, (relationship, nicknames) in people.items():
        subject = meant.get(name, (None, ""))[0]
        if subject is None or subject.slug:  # someone already there keeps what the user wrote about them
            continue
        theirs = [[*paths[e.path], texts[e.path]] for e in said.get(id(subject), [])]
        for nickname in nicknames[:MAX_ALIASES]:
            alias = words(nickname)
            # Real when one file gives both names, and it isn't just a part of the full one.
            if (alias and len(nickname) <= MAX_ALIAS_LENGTH and not _contains(subject.words, alias)
                    and any(any(_contains(t, alias) for t in file) and any(_contains(t, subject.words) for t in file)
                            for file in theirs)):
                subject.add_alias(nickname)
        if 0 < len(relationship) <= 80:
            relationships.setdefault(id(subject), []).append(relationship)

    kept: dict[int, PlannedPerson] = {}
    spelled: set[int] = set()  # new people whose full name is written in one of their files
    left: dict[str, str] = {}
    for entry, name, reason in answers:
        subject, why = meant[name] if name else (None, reason or "it doesn't say whom it is about")
        if subject is not None:
            why = _doubt(subject, subjects, paths[entry.path], [texts[entry.path]])
        if subject is None or why:
            left[entry.path] = why
            continue
        planned = kept.setdefault(id(subject), PlannedPerson(subject.name, subject.relationship, subject.aliases,
                                                             subject.slug))
        planned.files.append(entry.path)
        if any(_contains(text, subject.words) for text in [*paths[entry.path], texts[entry.path]]):
            spelled.add(id(subject))
    for key, planned in list(kept.items()):
        if planned.slug is None and key not in spelled:  # a name the model completed by itself
            left.update((path, f"no file spells out the name “{planned.name}”") for path in planned.files)
            del kept[key]
    for key, planned in kept.items():  # only what a file in their folder says
        if not planned.relationship:
            planned.relationship = next(
                (about for about in relationships.get(key, [])
                 if any(_contains(text, words(about)) for path in planned.files for text in [*paths[path], texts[path]])),
                "")
    filed = {path for planned in kept.values() for path in planned.files}
    return Plan(
        people=sorted(kept.values(), key=lambda p: fold(p.name)),
        left_out=[LeftOut(e.path, left.get(e.path, "the AI model did not place it"))
                  for e in entries if e.path not in filed],
    )


def _doubt(subject: _Subject, subjects: list[_Subject], path: list[Words], text: list[Words]) -> str:
    """Why a file may not be about `subject`, or ""."""
    in_path = subject.named_in(path, turned=True)
    found = in_path or subject.named_in(text, turned=True)
    if not found:
        return f"neither its path nor its first lines name {subject.name}"
    for other in subjects:
        if other is subject:
            continue
        # A path that names someone else settles it against `subject`; a text about one person may well name others.
        theirs = other.named_in(path) or (None if in_path else other.named_in(text))
        if not theirs or (len(theirs) < len(found) and _contains(found, theirs)):  # Minh, in "Trần Minh"
            continue
        if other.named_in(path) or _contains(theirs, found):
            return f"it could be about {subject.name} or {other.name}"
    return ""


def _batches(settings: Settings, entries: list[Entry]) -> list[list[Entry]]:
    local = settings.uses_local("text")
    most, chars = (LOCAL_BATCH_FILES, max(2_000, (settings.local_context - 4_500) * 3)) if local \
        else (BATCH_FILES, BATCH_CHARS)
    out: list[list[Entry]] = []
    size = 0
    for entry in entries:
        n = len(entry.path) + len(_head(settings, entry)) + 40
        if not out or len(out[-1]) >= most or size + n > chars:
            out.append([])
            size = 0
        out[-1].append(entry)
        size += n
    return out


def _head(settings: Settings, entry: Entry) -> str:
    return entry.head[:LOCAL_HEAD_CHARS if settings.uses_local("text") else HEAD_CHARS].strip()


async def _ask(gem: GeminiService, settings: Settings, batch: list[Entry], known: list[str]) -> FolderSorting:
    blocks = []
    for i, entry in enumerate(batch, 1):
        head = _head(settings, entry)
        blocks.append(f"=== FILE {i} | {entry.path} ===" + (f"\n{head}\n=== END FILE {i} ===" if head else ""))
    prompt = FOLDER_TASK.format(known="; ".join(known) or "(nobody)", count=len(batch), files="\n".join(blocks))
    if settings.uses_local("text"):  # whoever reads your notes also sorts them
        return await local_llm.structured(settings, prompt=prompt, schema=FolderSorting, system=FOLDER_SYSTEM,
                                          task="organize")
    result, _ = await gem.generate_structured(model=settings.model_analyze, contents=prompt, schema=FolderSorting,
                                              system=FOLDER_SYSTEM, thinking=settings.analyze_thinking,
                                              task="organize")
    return result


def _without_data_folders(entries: list[Entry]) -> tuple[list[Entry], list[LeftOut]]:
    """`entries` without those in a Shōgai data folder, and these folders. What is in one is sorted already, and the
    app's own can be there: Change folder… puts it in a folder "Shogai" when the one picked holds other things."""
    roots = sorted({m[1] for e in entries if (m := _DATA_FOLDER_RE.fullmatch(e.path))}, key=len)
    if not roots:
        return entries, []
    rest, inside = [], dict.fromkeys(roots, 0)
    for entry in entries:
        root = next((r for r in roots if entry.path.startswith(r)), None)  # the outermost one
        if root is None:
            rest.append(entry)
        else:
            inside[root] += 1
    return rest, [LeftOut(root.rstrip("/"), f"a Shōgai data folder ({_count(n, 'file')})")
                  for root, n in sorted(inside.items()) if n]


async def make_plan(gem: GeminiService, settings: Settings, entries: list[Entry],
                    known: list[Person] | None = None) -> Plan:
    """Whom each file is about. Nothing is written. `known`: the people already in Shōgai."""
    known = known or []
    entries, skipped = _without_data_folders(entries)
    if skipped and not entries:
        raise OrganizeError("This folder is already in Shōgai's format (it has people/…/profile.md): import it instead.")
    if len(entries) > MAX_FILES:
        raise OrganizeError(f"{len(entries)} files is too many at once (at most {MAX_FILES}): pick a smaller folder.")
    entries = sorted({e.path: e for e in entries}.values(), key=lambda e: e.path)
    unreadable = {e.path: why for e in entries if (why := _readable(e))}
    usable = [e for e in entries if e.path not in unreadable]

    answers: list[tuple[Entry, str, str]] = []
    people: dict[str, tuple[str, list[str]]] = {}
    names = [p.name + (f" (also {', '.join(p.aliases)})" if p.aliases else "") for p in known]
    with local_llm.session():
        for batch in _batches(settings, usable):
            result = await _ask(gem, settings, batch, [*names, *people])
            for person in result.people:
                name = " ".join(person.name.split())
                before = people.get(name, ("", []))
                people[name] = (before[0] or " ".join(person.relationship.split()), [*before[1], *person.nicknames])
            placed: dict[int, tuple[str, str]] = {}
            twice = set()
            for answer in result.files:
                name = " ".join(answer.person.split())
                if answer.file in placed and placed[answer.file][0] != name:
                    twice.add(answer.file)
                placed[answer.file] = (name, " ".join(answer.reason.split())[:120])
            for i, entry in enumerate(batch, 1):
                if i in twice:
                    answers.append((entry, "", "it is about more than one person"))
                elif i in placed:
                    answers.append((entry, *placed[i]))
    plan = check(usable, answers, people, known)
    plan.left_out = sorted([*plan.left_out, *(LeftOut(path, why) for path, why in unreadable.items())],
                           key=lambda out: out.path)
    plan.skipped = skipped
    return plan


# -------------------------------------------------------------------- folders
@dataclass
class Filed:
    slug: str
    name: str
    added: int = 0
    duplicates: int = 0  # files already in their folder
    filled: list[str] = field(default_factory=list)  # contact details found in the notes


def file_person(store: Store, planned: PlannedPerson, files: list[tuple[str, Path]]) -> Filed:
    """Put `files`, (path in the picked folder, where it is now), in the person's folder, creating it for someone new.
    The files are copied and compared; a file already there is not added again."""
    person = store.get(planned.slug) if planned.slug else store.create(
        planned.name, planned.relationship, clean_aliases(planned.name, planned.aliases))
    slug = person.slug
    done = Filed(slug, person.name)
    sizes = {source.stat().st_size for _, source in files}
    have = {_digest(p) for p in store.media_dir(slug).glob("*") if p.is_file() and p.stat().st_size in sizes}
    found: list[dict[str, Any]] = []
    for path, source in files:
        digest = _digest(source)
        if digest in have:
            done.duplicates += 1
            continue
        have.add(digest)
        dest = store.new_media_path(slug, path)
        while dest.exists():
            dest = store.new_media_path(slug, path)
        partial = dest.with_name(f".{dest.name}.part")
        try:
            shutil.copyfile(source, partial)
            if _digest(partial) != digest:
                raise OrganizeError("A copied file differs from its original: did it change meanwhile? Try again.")
            os.replace(partial, dest)
        finally:
            partial.unlink(missing_ok=True)
        done.added += 1
        if dest.suffix.lower() in NOTE_TYPES:
            text = dest.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
            found.append(extract_from_note(text, [person.name, slug, *person.aliases]))
            _keep_note(store, slug, path, f"media/{dest.name}", text)
    if done.added:
        details = _agreed(found)
        done.filled = store.fill_properties(slug, details) if details else []
        store.save_profile(slug, backup=False)  # lists the new sources
    return done


def _keep_note(store: Store, slug: str, path: str, media: str, text: str) -> None:
    body = split_frontmatter(text)[1].strip()
    if not body or len(body) > MAX_NOTE_CHARS:
        return
    title = os.path.splitext(os.path.basename(path))[0].strip() or "Note"
    store.add_source(slug, kind="text", title=title, summary="", original=path, media=media,
                     markdown=f"# {title}\n\n_Kept as written, from an organized folder. Rebuild the profile to have the "
                              f"AI model read it._\n\n{body}")


def _agreed(found: list[dict[str, Any]]) -> dict[str, Any]:
    """The contact details the notes agree on: two phone numbers leave the phone empty."""
    out: dict[str, Any] = {}
    for key in dict.fromkeys(k for details in found for k in details):
        values = [details[key] for details in found if key in details]
        if key == "related_webs":
            out[key] = list(dict.fromkeys(url for urls in values for url in urls))
        elif len({re.sub(r"[\s.-]", "", str(v)).casefold() for v in values}) == 1:
            out[key] = values[0]
    return out


# --------------------------------------------------------------- command line
def scan(folder: Path) -> dict[str, tuple[Entry, Path]]:
    """Every file under folder by its path, hidden files and links left out."""
    out: dict[str, tuple[Entry, Path]] = {}
    for where, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            source = Path(where) / name
            if name.startswith(".") or source.is_symlink() or not source.is_file():
                continue
            path = unicodedata.normalize("NFC", str(Path(folder.name) / source.relative_to(folder)))
            head = ""
            if _is_text(name):
                with source.open("rb") as f:
                    head = f.read(HEAD_CHARS * 4).decode("utf-8", errors="replace").lstrip("\ufeff")[:HEAD_CHARS]
            out[path] = (Entry(path, source.stat().st_size, head), source)
    return out


def _is_text(name: str) -> bool:
    try:
        return detect_kind(name).is_text
    except IngestError:
        return False


def _count(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def describe(plan: Plan) -> str:
    """The plan as Markdown."""
    lines = []
    for p in plan.people:
        about = f" ({p.relationship})" if p.relationship else ""
        lines += [f"## {p.name}{about}", "", *(f"- {path}" for path in p.files), ""]
    if plan.left_out:
        lines += [f"## Left out ({len(plan.left_out)})", ""]
        lines += [f"- {out.path}: {out.reason}" for out in plan.left_out] + [""]
    if plan.skipped:
        lines += ["## Not read", "", *(f"- {out.path}: {out.reason}" for out in plan.skipped)]
    return "\n".join(lines).strip()


def build(plan: Plan, sources: dict[str, Path], out: Path) -> list[Filed]:
    """Make `out`, a new or empty folder, a Shōgai data folder with the people of the plan. All or nothing."""
    kept = [sources[path] for p in plan.people for path in p.files]
    _need_space(out, sum(p.stat().st_size for p in kept), "the new folder")
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = out.parent / f".{out.name}.organizing-{_stamp()}"
    try:
        store = Store(staging)
        os.chmod(staging, 0o700)  # personal data: readable only by you
        filed = [file_person(store, p, [(path, sources[path]) for path in p.files]) for p in plan.people]
        atomic_write(staging / REPORT_FILE, f"# How this folder was organized\n\n{describe(plan)}\n")
        if out.exists():
            for entry in out.iterdir():
                entry.unlink()  # only .DS_Store and the like: `organize` checked
            out.rmdir()
        staging.rename(out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return filed


def organize(settings: Settings, folder: Path, out: Path, *, dry_run: bool = False, yes: bool = False,
             gem: GeminiService | None = None) -> int:
    """`python -m shogai organize FOLDER NEW_FOLDER`. Returns the exit code."""
    folder, out = folder.expanduser().resolve(), out.expanduser().resolve()
    if not folder.is_dir():
        raise DataFolderError(f"{folder} is not a folder.")
    if _inside(out, folder) or _inside(folder, out):
        raise DataFolderError(f"{out} and {folder} are inside one another: choose a new folder elsewhere.")
    if out.exists() and (not out.is_dir() or any(e.name not in IGNORED or e.is_dir() for e in out.iterdir())):
        raise DataFolderError(f"{out} is not empty: choose a new or empty folder.")
    found = scan(folder)
    if not found:
        raise DataFolderError(f"{folder} has no files.")
    reader = "The local model" if settings.uses_local("text") else "Gemini"
    print(f"{reader} is sorting {_count(len(found), 'file')} by their paths and the first lines of the text files…", flush=True)
    plan = asyncio.run(make_plan(gem or GeminiService(settings), settings, [entry for entry, _ in found.values()]))
    print(f"\n{describe(plan)}\n")
    if not plan.people:
        print("No file is clearly about one person: nothing to create.")
        return 1
    if dry_run:
        print("Nothing was created (--dry-run).")
        return 0
    files = sum(len(p.files) for p in plan.people)
    question = f"Create {_count(len(plan.people), 'person', 'people')} with {_count(files, 'file')} in {out}? [y/N] "
    if not yes and input(question).strip().lower() not in {"y", "yes"}:
        print("Nothing was created.")
        return 1
    filed = build(plan, {path: source for path, (_, source) in found.items()}, out)
    same = sum(f.duplicates for f in filed)
    print(f"Created {_count(len(filed), 'person', 'people')} with {_count(sum(f.added for f in filed), 'file')} in {out}"
          + (f" ({_count(same, 'identical copy', 'identical copies')} skipped)" if same else "")
          + f". {folder} is unchanged.\n"
          f"To use it, import it: python -m shogai import {out}")
    return 0
