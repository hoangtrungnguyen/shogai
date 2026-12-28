"""The API routes that people and organizations share: their profile file and nicknames, sources, observations, stored
originals, rebuild and review chat, under /api/people/{slug} and /api/orgs/{slug}."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

from fastapi import APIRouter
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import heic
from .corrections import Corrector
from .gemini import friendly_error
from .ingest import IngestPipeline
from .jobs import JobManager
from .observations import ObservationItem, corrected_on, parse_observations
from .resources import Resources
from .store import Person

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def sse(data: dict[str, Any], event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None and event_id >= 0 else ""
    return f"{head}data: {json.dumps(data, ensure_ascii=False)}\n\n"


class RawUpdate(BaseModel):
    markdown: str


class AliasesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aliases: list[str]  # the whole list: [] removes them all


class ObservationsWrite(BaseModel):
    observations: list[ObservationItem] = Field(max_length=300)


class ChatMessage(BaseModel):
    role: str
    content: str


class ReviewRequest(BaseModel):
    messages: list[ChatMessage]
    sources: list[str] = []  # the source ids under review (those a consume just added)


def subject_router(
    pipeline: IngestPipeline,
    corrector: Corrector,
    resources: Resources,
    jobs: JobManager,
    view: Callable[[Person], dict[str, Any]],  # what the page of a person or an organization shows
    require_gemini: Callable[..., None],
) -> APIRouter:
    """The shared routes for the people, or with the pipeline and corrector of `store.orgs`, the organizations."""
    db, settings = pipeline.store, pipeline.settings
    router = APIRouter(prefix=f"/api/{db.folder}/{{slug}}", tags=[db.folder])

    @router.get("")
    def get_subject(slug: str):
        return view(db.get(slug))

    @router.put("")
    def update_subject(slug: str, body: RawUpdate):
        return view(db.write_raw(slug, body.markdown))

    @router.put("/aliases")
    def set_aliases(slug: str, body: AliasesUpdate):
        """Replace the nicknames; they are tidied, and the person's own name is left out."""
        return view(db.set_aliases(slug, body.aliases))

    @router.delete("")
    def delete_subject(slug: str):
        trash = db.delete(slug)
        return {"deleted": slug, "moved_to": str(trash)}

    @router.post("/rebuild", status_code=202)
    async def rebuild_profile(slug: str):
        require_gemini("synthesize")
        subject = db.get(slug)
        job = jobs.create("rebuild", db.ref(slug), subject.name, f"Rebuild {subject.name}'s profile")
        job.task = asyncio.create_task(pipeline.rebuild(job, slug))
        return job.snapshot()

    # ---------------------------------------------------------------- sources
    @router.get("/sources")
    def list_sources(slug: str):
        return [r.to_dict() for r in db.list_sources(slug)]

    @router.get("/sources/{source_id}")
    def get_source(slug: str, source_id: str):
        record, markdown = db.get_source(slug, source_id)
        return {**record.to_dict(), "markdown": markdown, "links": resources.links(markdown)}

    @router.get("/sources/{source_id}/observations")
    def get_observations(slug: str, source_id: str):
        record, markdown = db.get_source(slug, source_id)
        return {
            "source": record.to_dict(),
            "observations": [o.model_dump() for o in parse_observations(markdown)],
            "corrected": corrected_on(markdown),
        }

    @router.put("/sources/{source_id}/observations")
    def put_observations(slug: str, source_id: str, body: ObservationsWrite):
        """Replace the observations of a source note with the user's corrected list (undoable)."""
        change = corrector.set_observations(slug, source_id, body.observations)
        return {**get_observations(slug, source_id), "change": change.to_event()["change"] if change else None}

    @router.delete("/sources/{source_id}")
    def delete_source(slug: str, source_id: str):
        record, _ = db.get_source(slug, source_id)
        db.trash_source(slug, record.id)
        return {"deleted": record.id}

    # ------------------------------------------------------------------ media
    @router.get("/media")
    def list_media(slug: str):
        return db.list_media(slug)

    @router.get("/media/{name}")
    async def get_media(slug: str, name: str, preview: bool = False):
        """The stored original. With ?preview=1, a HEIC / HEIF photo comes as PNG, which every browser shows."""
        path = db.media_file(slug, name)
        if preview and heic.is_heic(path.name):
            try:
                png = await heic.preview(path, db.previews_dir / slug, settings)
                return FileResponse(png, media_type="image/png")
            except heic.HeicError as exc:
                logging.getLogger("shogai").warning("No PNG preview for a HEIC photo: %s", exc)
        return FileResponse(path)

    @router.delete("/media/{name}")
    def delete_media(slug: str, name: str):
        """Move a stored original and the source notes made from it to data/.trash."""
        result = db.trash_media(slug, name)
        return {k: v for k, v in result.items() if k != "trashed"}

    # ------------------------------------------------------------ review chat
    @router.post("/review")
    async def review_chat(slug: str, body: ReviewRequest):
        require_gemini("review")
        db.get(slug)
        messages = [m.model_dump() for m in body.messages]

        async def stream():
            try:
                async for event in corrector.chat(slug, messages, body.sources):
                    yield sse(event)
            except Exception as exc:  # noqa: BLE001
                yield sse({"type": "error", "message": friendly_error(exc)})

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    return router
