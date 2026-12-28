"""Feature 1 — Consume Info: route each input to its Gemini analyzer, save one
source file per input, then merge everything into the profile.md of the person or the organization."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from . import local_llm
from .analyzers import ANALYZERS, AnalysisResult, Analyzer, Item, SubjectContext
from .config import Settings
from .gemini import GeminiService, friendly_error
from .graph import link_people
from .jobs import Job
from .properties import extract_from_note, merge_found, org_properties_from_links, properties_from_links
from .resources import Resources, unlinked
from .store import Person, Store
from .synthesis import SourceDoc, Synthesizer, apply_update, contact_details, synthesize_profile

log = logging.getLogger("shogai")

IMAGE_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif",
}
VIDEO_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
    ".mpeg": "video/mpeg", ".mpg": "video/mpeg", ".avi": "video/x-msvideo", ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv", ".3gp": "video/3gpp",
}
AUDIO_TYPES = {
    ".mp3": "audio/mp3", ".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac",
    ".aif": "audio/aiff", ".aiff": "audio/aiff", ".weba": "audio/webm",
}
# Video containers that may hold sound only. Browsers record voice memos as .webm (MediaRecorder), and
# a dropped .webm reads as video unless the user, or the recorder's audio/webm type, says it is audio.
AUDIO_IN_VIDEO_TYPES = {".webm": "audio/webm"}
DOCUMENT_TYPES = {".pdf": "application/pdf"}
TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".html", ".htm", ".xml",
    ".yaml", ".yml", ".srt", ".vtt", ".rtf",
}
KINDS = {"image", "text", "video", "audio", "academic"}
MAX_PARALLEL = 3


class IngestError(ValueError):
    """Bad ingest input (reported to the client as HTTP 400)."""


@dataclass
class FileKind:
    kind: str
    mime_type: str
    is_text: bool = False


def detect_kind(filename: str, content_type: str | None = None, requested: str | None = None) -> FileKind:
    """Pick the analyzer for an uploaded file; `requested` lets the user override when sensible."""
    ext = os.path.splitext(filename or "")[1].lower()
    ctype = (content_type or "").split(";")[0].strip().lower()
    requested = (requested or "").strip().lower() or None
    if requested and requested not in KINDS:
        raise IngestError(f"Unknown source type {requested!r} for {filename}.")

    if ext in IMAGE_TYPES or (not ext and ctype in IMAGE_TYPES.values()):
        _require(requested, {"image"}, filename)
        return FileKind("image", IMAGE_TYPES.get(ext, ctype))
    if ext in AUDIO_IN_VIDEO_TYPES and (requested == "audio" or (not requested and ctype.startswith("audio/"))):
        return FileKind("audio", AUDIO_IN_VIDEO_TYPES[ext])
    if ext in VIDEO_TYPES or (not ext and ctype.startswith("video/")):
        _require(requested, {"video"}, filename)
        return FileKind("video", VIDEO_TYPES.get(ext, ctype))
    if ext in AUDIO_TYPES or (not ext and ctype.startswith("audio/")):
        _require(requested, {"audio", "video"}, filename)
        return FileKind("audio", AUDIO_TYPES.get(ext, ctype))
    if ext in DOCUMENT_TYPES or ctype == "application/pdf":
        _require(requested, {"academic", "text"}, filename)
        return FileKind(requested or "academic", "application/pdf")
    if ext in TEXT_EXTENSIONS or ctype.startswith("text/") or ctype == "application/json":
        _require(requested, {"text", "academic"}, filename)
        return FileKind(requested or "text", "text/plain", is_text=True)
    raise IngestError(
        f"Unsupported file type for {filename!r}. Supported: images (jpg, png, webp, heic), "
        "videos (mp4, mov, webm…), audio (mp3, wav, m4a…), PDFs and text files."
    )


def _require(requested: str | None, allowed: set[str], filename: str) -> None:
    if requested and requested not in allowed:
        raise IngestError(f"{filename} cannot be processed as {requested!r} (allowed: {', '.join(sorted(allowed))}).")


_YOUTUBE_RE = re.compile(r"^(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)$", re.I)
_SOCIAL_HOST_RE = re.compile(r"^(?:[\w-]+\.)*(?:facebook|instagram|linkedin|github)\.com$", re.I)


def link_kind(url: str, requested: str | None = None) -> str:
    """Analyzer for a link: YouTube is video, social profiles are web pages, anything else a paper."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise IngestError(f"Not a valid http(s) link: {url!r}")
    youtube = bool(_YOUTUBE_RE.match(parsed.netloc))
    requested = (requested or "").strip().lower() or None
    if requested:
        if requested not in {"video", "academic", "text"}:
            raise IngestError(f"Links can be processed as video, academic or text, not {requested!r}.")
        if requested == "video" and not youtube:
            raise IngestError("Only YouTube links can be analyzed as video. Download the video and upload it instead.")
        return requested
    if youtube:
        return "video"
    return "text" if _SOCIAL_HOST_RE.match(parsed.hostname or "") else "academic"


@dataclass
class IngestRequest:
    slug: str
    items: list[Item]
    cleanup: list[Path] = field(default_factory=list)


class IngestPipeline:
    """Consume sources about someone in `store`: a person, or an organization with `store.orgs`."""

    def __init__(
        self,
        store: Store,
        gem: GeminiService,
        settings: Settings,
        analyzers: dict[str, Analyzer] | None = None,
        synthesizer: Synthesizer | None = None,
    ):
        self.store = store
        self.gem = gem
        self.settings = settings
        self.analyzers = analyzers or ANALYZERS
        self.synthesizer = synthesizer or synthesize_profile
        self._merge_locks: dict[str, asyncio.Lock] = {}

    def merge_lock(self, slug: str) -> asyncio.Lock:
        return self._merge_locks.setdefault(slug, asyncio.Lock())

    def subject_context(self, slug: str) -> SubjectContext:
        person = self.store.get(slug)
        known = person.summary + "\n\n" + person.body if person.summary else person.body
        if "_Nothing recorded yet." in known:
            known = ""
        return SubjectContext(
            slug=slug,
            name=person.name,
            relationship=person.relationship,
            aliases=person.aliases,
            known=known[:4000],
            kind=person.kind,
        )

    async def run(self, job: Job, req: IngestRequest) -> None:
        try:
            with local_llm.session():
                await self._run(job, req)
        except Exception as exc:  # noqa: BLE001 - surface every failure to the UI
            await job.finish("error", {"type": "error", "message": friendly_error(exc)})
        finally:
            for path in req.cleanup:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    async def _run(self, job: Job, req: IngestRequest) -> None:
        slug = req.slug
        await job.emit({
            "type": "plan",
            "items": [{"id": i.id, "kind": i.kind, "label": i.label} for i in req.items],
        })
        ctx = self.subject_context(slug)
        await job.emit({"type": "stage", "stage": "analyzing", "message": f"Analyzing {len(req.items)} source(s)…"})

        sem = asyncio.Semaphore(MAX_PARALLEL)
        results: dict[str, AnalysisResult] = {}
        errors: dict[str, str] = {}

        async def run_item(item: Item) -> None:
            async with sem:
                async def status(message: str) -> None:
                    await job.emit({"type": "item", "id": item.id, "status": "running", "message": message})

                await status("Starting…")
                try:
                    analyzer = self.analyzers[item.kind]
                    result = await analyzer(self.gem, self.settings, ctx, item, status)
                    # Lists show these two as plain text; the source note keeps the [[links]] in them.
                    result.analysis.title = unlinked(result.analysis.title)
                    result.analysis.summary = unlinked(result.analysis.summary)
                    results[item.id] = result
                    await job.emit({
                        "type": "item", "id": item.id, "status": "done",
                        "message": result.analysis.title,
                        "summary": result.analysis.summary,
                        "observations": len(result.analysis.observations),
                        "about_subject": result.analysis.about_subject,
                    })
                except Exception as exc:  # noqa: BLE001
                    errors[item.id] = friendly_error(exc)
                    await job.emit({"type": "item", "id": item.id, "status": "error", "message": errors[item.id]})

        await asyncio.gather(*(run_item(item) for item in req.items))
        ordered = [results[i.id] for i in req.items if i.id in results]
        failed = [{"id": k, "message": v} for k, v in errors.items()]
        # A profile link added for this person fills its property even when Gemini could not open the
        # page: Instagram, and most Facebook and LinkedIn pages, only show it a login screen.
        read_links = org_properties_from_links if self.store.kind == "org" else properties_from_links
        from_links = read_links(i.url for i in req.items if i.url)
        link_filled = self.store.fill_properties(slug, from_links) if from_links else []
        link_changes = ["Filled properties from the links: " + ", ".join(link_filled)] if link_filled else []
        if not ordered:
            if not link_filled:
                raise RuntimeError("None of the sources could be analyzed. " + " | ".join(errors.values()))
            await job.finish("done", {"type": "done", "result": {
                "person": self.store.ref(slug), "name": ctx.name, "sources": [], "changes": link_changes,
                "failed": failed,
            }})
            return

        await job.emit({"type": "stage", "stage": "saving", "message": "Saving source notes…"})
        docs = []
        item_ids: dict[str, str] = {}  # which consumed item each note came from, to open its observations
        avatar = None
        for result in ordered:
            item = result.item
            record = self.store.add_source(
                slug,
                kind=item.kind,
                title=result.analysis.title,
                summary=result.analysis.summary,
                markdown=result.markdown,
                original=item.original,
                media=item.media,
                note=item.note or None,
                url=item.url,
                extra={"model": result.model, **result.extra_meta},
            )
            docs.append((record, result.markdown))
            item_ids[record.id] = item.id
            if result.is_portrait and item.media and avatar is None:
                avatar = item.media

        person = self.store.get(slug)
        await job.emit({"type": "stage", "stage": "merging", "message": f"Updating {person.name}'s profile…"})
        async with self.merge_lock(slug):
            person = self.store.get(slug)
            try:
                update = await self.synthesizer(self.gem, self.settings, person, docs)
                person = apply_update(self.store, person, update, avatar)
                update.changes += self._fill(person, contact_details(update, docs), [r.item.text for r in ordered])
                update.changes += self._link_changes(slug)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"Sources were saved ({', '.join(r.id for r, _ in docs)}), but merging them into the profile "
                    f"failed: {friendly_error(exc)} — use 'Rebuild profile' to retry."
                ) from exc

        await job.finish("done", {
            "type": "done",
            "result": {
                "person": self.store.ref(slug),
                "name": person.name,
                "sources": [{**r.to_dict(), "item": item_ids[r.id]} for r, _ in docs],
                "changes": update.changes + link_changes,
                "failed": failed,
            },
        })

    def _fill(self, person: Person, found: dict, notes: Iterable[str | None] = ()) -> list[str]:
        """Contact details written in the sources (and a priority, in the notes about a person) fill the empty
        properties."""
        if self.store.kind == "person":
            for note in filter(None, notes):
                merge_found(found, extract_from_note(note, [person.name, person.slug, *person.aliases]))
        filled = self.store.fill_properties(person.slug, found) if found else []
        return ["Filled properties from the notes: " + ", ".join(filled)] if filled else []

    def _link_changes(self, slug: str) -> list[str]:
        """Link a person to the people their notes and profile name, and anyone to what their notes [[link]] to (the
        References section)."""
        try:
            added = link_people(self.store, [slug])["added"].get(slug, []) if self.store.kind == "person" else []
            names = [self.store.get(s).name for s in added] + Resources(self.store).link_notes(self.store, slug)
        except Exception:  # noqa: BLE001 — linking is a bonus; never fail the merge over it
            log.exception("Could not link a profile to what its notes name")  # no name in the log
            return []
        return ["Linked to " + ", ".join(names) + " (References)"] if names else []

    async def rebuild(self, job: Job, slug: str) -> None:
        """Re-merge every saved source into the profile (recovery / refresh)."""
        try:
            person = self.store.get(slug)
            records = self.store.list_sources(slug)
            if not records:
                raise RuntimeError(f"This {self.store.noun} has no sources yet.")
            await job.emit({"type": "stage", "stage": "merging",
                            "message": f"Rebuilding {person.name}'s profile from {len(records)} source(s)…"})
            docs = [(r, self.store.get_source(slug, r.id)[1]) for r in records]
            async with self.merge_lock(slug):
                person = self.store.get(slug)
                update = await self.synthesizer(self.gem, self.settings, person, docs)
                person = apply_update(self.store, person, update)
                update.changes += self._fill(person, contact_details(update, docs)) + self._link_changes(slug)
            await job.finish("done", {"type": "done", "result": {
                "person": self.store.ref(slug), "name": person.name, "sources": [], "changes": update.changes,
                "failed": [],
            }})
        except Exception as exc:  # noqa: BLE001
            await job.finish("error", {"type": "error", "message": friendly_error(exc)})
