"""Shōgai HTTP API (FastAPI). Run with `uv run shogai` or `uv run uvicorn shogai.main:app --reload`."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import date as Date
from datetime import datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import heic, model_choices, privacy, usage
from .local_runner import LocalRunner, RunnerError
from .model_download import DownloadError
from .advisor import Advisor
from .analyzers import Analyzer, Item
from .config import (BUILD_COMMIT, BUILD_DATE, LOCAL_JOBS, VERSION, Settings, load_settings, missing_key_message,
                     offline_message)
from .corrections import ConflictError, Corrector
from .feedback import VOCAB as FEEDBACK_VOCAB
from .feedback import ConsentRequired, Feedback, FeedbackUnavailable
from .gemini import GeminiService, friendly_error
from .graph import build_graph, link_people
from .ingest import IngestError, IngestPipeline, IngestRequest, detect_kind, link_kind
from .jobs import JobManager
from .keychain import AppKeys, KeychainError
from .observations import ObservationItem, corrected_on, parse_observations
from .library import Library
from .properties import migrate_properties
from .public import (
    REQUEST_STATUSES,
    REQUESTS_DIR,
    PublicFolder,
    PublicServer,
    RequestQueue,
    create_public_app,
    draft_reply,
    public_router,
)
from .public_ask import PublicAsk
from .relay import Relay, RelayError
from .resources import Resources
from .store import InvalidValue, NotFound, Person, Store, StoreError, atomic_write, now_iso, safe_filename, slugify
from .synthesis import Synthesizer
from .updates import UpdateError, Updates
from .updates_ubuntu import updates_for

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
MAX_TEXT_FILE_BYTES = 8 * 1024 * 1024
PUBLIC_PROFILE_OFF = "The public profile is off (SHOGAI_PUBLIC_PROFILE=off)."


def sse(data: dict[str, Any], event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None and event_id >= 0 else ""
    return f"{head}data: {json.dumps(data, ensure_ascii=False)}\n\n"


class PersonCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    relationship: str = ""
    aliases: list[str] = []
    tags: list[str] = []


class RawUpdate(BaseModel):
    markdown: str


class PropertiesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: int | None = Field(default=None, ge=1)  # 1 = highest; null resets to the default (4)
    follow_up: bool | None = None
    phone: str | None = None
    email: str | None = None
    linkedin: str | None = None
    facebook: str | None = None
    instagram: str | None = None
    github: str | None = None
    blog: str | None = None
    related_webs: list[str] | None = None


class AliasesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aliases: list[str]  # the whole list: [] removes them all


class FollowUpCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["check-in", "promise"]  # a check-in you schedule, or a promise to keep
    title: str = Field(min_length=1, max_length=200)
    date: Date
    start: str | None = Field(default=None, max_length=5)  # HH:MM; none = all day
    end: str | None = Field(default=None, max_length=5)  # HH:MM, after start
    note: str = Field(default="", max_length=2000)


class FollowUpPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    done: bool


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    focus: list[str] = []


class ModelsBody(BaseModel):
    providers: dict[str, Literal["gemini", "local"] | None]


class LocalStartBody(BaseModel):
    context: int


class GeminiKeyBody(BaseModel):
    key: str = Field(max_length=1000)


class ReviewRequest(BaseModel):
    messages: list[ChatMessage]
    sources: list[str] = []  # the source ids under review (those a consume just added)


class IntentionWrite(BaseModel):
    markdown: str = Field(max_length=100_000)


class ObservationsWrite(BaseModel):
    observations: list[ObservationItem] = Field(max_length=300)


class ResourceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=1000)
    url: str = Field(default="", max_length=4000)
    markdown: str = Field(default="", max_length=1_000_000)  # the note; [[Name]] links to a resource or a person


class PublicFileWrite(BaseModel):
    markdown: str = Field(max_length=1_000_000)


class ReplyBody(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    publish: bool = False  # also append the question and this reply to faq.md (public)
    ai: bool = False  # AI drafted this reply; the sender sees that too


class DeclineBody(BaseModel):
    message: str = Field(default="", max_length=20_000)
    ai: bool = False


class DraftBody(BaseModel):
    instructions: str = Field(default="", max_length=4000)


class RelayConnect(BaseModel):
    server: str = Field(min_length=1, max_length=500)
    code: str = Field(default="", max_length=200)  # the relay's sign-up code, if it has one


class FeedbackConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow: bool


class FeedbackRating(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: int = Field(ge=1, le=5)
    chips: list[str] = Field(default=[], max_length=20)
    text: str = Field(default="", max_length=1000)


class FeedbackPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str = Field(max_length=40)  # a route template such as "person", never a path


class UpdateAuto(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto: bool  # look for a new version once a day


class UpdateVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(max_length=60)  # the version the user was shown


class RelayKeyCreate(BaseModel):
    label: str = Field(default="", max_length=80)  # whom the key is for; stays in this app


def circle_matches(people: list[Person]) -> dict[str, dict[str, Any]]:
    """Name or alias (as a slug) -> the one person in the circle it belongs to; shared keys are left out."""
    found: dict[str, dict[str, Any] | None] = {}
    for p in people:
        info = {"slug": p.slug, "name": p.name, "relationship": p.relationship, "avatar": p.avatar}
        for key in {slugify(n) for n in [p.name, *p.aliases]} - {""}:
            found[key] = None if key in found and found[key] != info else info
    return {k: v for k, v in found.items() if v}


def create_app(
    settings: Settings | None = None,
    gemini: GeminiService | None = None,
    analyzers: dict[str, Analyzer] | None = None,
    synthesizer: Synthesizer | None = None,
    relay_transport: Any = None,  # tests: an httpx transport that reaches a relay app in-process
    feedback: Feedback | None = None,  # tests: one with a fake transport and clock
    updates: Updates | None = None,  # tests: likewise, with a key of their own
) -> FastAPI:
    settings = settings or load_settings()
    if settings.choices is None:  # the Models page's choices; every component shares this settings object
        settings = settings.with_overrides(
            choices=model_choices.ModelChoices(settings.data_dir / model_choices.CHOICES_FILE))
    if settings.desktop and settings.app_keys is None:  # the macOS app keeps its Gemini key in the keychain
        settings = settings.with_overrides(app_keys=AppKeys())
    store = Store(settings.data_dir)
    migrated = migrate_properties(store)
    if migrated["upgraded"]:
        logging.getLogger("shogai").warning(
            "Upgraded the properties of %d profile(s); %d value(s) filled from their notes.",
            migrated["upgraded"], migrated["filled"],
        )
    gem = gemini or GeminiService(settings)
    runner = LocalRunner(settings)
    # Ratings and weekly usage counts for the developer, only once the user allows it (feedback.py, TSK-009.10).
    feedback = feedback or Feedback(settings)
    usage.on_record(settings.usage_log_path, feedback.count_model_call)
    jobs = JobManager(on_finish=feedback.count_job)
    updates = updates or updates_for(settings)  # the app's own updates (updates.py, updates_ubuntu.py)
    pipeline = IngestPipeline(store, gem, settings, analyzers=analyzers, synthesizer=synthesizer)
    advisor = Advisor(store, gem, settings)
    corrector = Corrector(store, gem, settings)
    library = Library(store, gem, settings)
    resources = Resources(store)
    tmp_root = settings.data_dir / ".tmp"
    folder = PublicFolder(settings.public_root, store.trash_dir)
    queue = RequestQueue(settings.data_dir / REQUESTS_DIR, store.trash_dir)
    relay = Relay(settings.data_dir, queue, folder, settings.relay_poll, transport=relay_transport)

    def person_view(person: Person) -> dict[str, Any]:
        """A person as their page shows them, with where the [[links]] in their profile and intention lead."""
        return {**person.to_dict(), "links": resources.links(f"{person.body}\n{person.intention}")}

    def circle() -> dict[str, Any]:
        return build_graph(store, [r.name for r in resources.list()])

    def relay_url() -> str | None:
        return relay.state.share_url if relay.state.connected else None

    # The public listener: your public notes, read-only, on a port of its own. Requests come through the relay.
    # With the public profile off (SHOGAI_PUBLIC_PROFILE=off, as the Mac app sets it) it never starts.
    # `ask` lets visitors ask an AI that reads those notes and nothing else (SHOGAI_PUBLIC_ASK, off by default).
    ask = PublicAsk(settings, folder, gem) if settings.public_profile and settings.public_ask else None
    public_server = None
    if settings.public_profile and settings.public_port:
        public_app = create_public_app(settings, folder=folder, relay_url=relay_url, ask=ask)
        public_server = PublicServer(public_app, settings.public_host, settings.public_port, settings.public_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if public_server:
            await public_server.start()
        relay.start()
        feedback.start()  # sends only what the user allowed; without consent it does nothing
        await run_in_threadpool(updates.start)
        if settings.desktop:  # the macOS app: the local model starts and stops with it
            outcome = await run_in_threadpool(runner.autostart)
            logging.getLogger("shogai").warning("Local model: %s", outcome)
        # Read the notes into the search index in the background, so the first quick search is quick too.
        threading.Thread(target=store.index_notes, name="index-notes", daemon=True).start()
        yield
        feedback.stop()
        await run_in_threadpool(updates.stop)  # a download resumes at the next Download
        await relay.stop()
        if public_server:
            await public_server.stop()
        # Stopping (a deploy, `docker compose stop`, Ctrl-C): let running jobs write their
        # results instead of cancelling them half-way.
        await jobs.drain(settings.shutdown_grace)
        await run_in_threadpool(runner.download.stop)  # resumes at the next Download
        if settings.desktop:
            await run_in_threadpool(runner.stop_started)

    app = FastAPI(title="Shōgai API", version=VERSION, lifespan=lifespan)
    app.state.settings = settings
    app.state.store = store
    app.state.jobs = jobs
    app.state.public_server = public_server
    app.state.relay = relay
    app.state.feedback = feedback
    app.state.updates = updates
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(privacy.NoStoreMiddleware)  # no disk cache keeps a copy of personal data (privacy.py)

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ConflictError)
    async def _conflict(_: Request, exc: ConflictError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(StoreError)
    async def _store_error(_: Request, exc: StoreError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(InvalidValue)
    async def _invalid_value(_: Request, exc: InvalidValue):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(IngestError)
    async def _ingest_error(_: Request, exc: IngestError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RelayError)
    async def _relay_error(_: Request, exc: RelayError):
        # The relay refused (wrong sign-up code, unknown key…) -> 400; unreachable or failing -> 502.
        return JSONResponse({"detail": str(exc)}, status_code=400 if exc.status and exc.status < 500 else 502)

    def require_gemini(*jobs: str) -> None:
        """503 unless Gemini is set up, or one of these jobs runs on the local model or your own server (they report
        their own errors)."""
        if any(settings.uses_local(job) for job in jobs) or ("reply" in jobs and settings.outbound_client):
            return
        if settings.offline:
            raise HTTPException(503, offline_message("Gemini"))
        if not gem.configured:
            raise HTTPException(503, missing_key_message(settings.app_keys is not None))

    # ----------------------------------------------------------------- health
    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "version": VERSION,
            "commit": BUILD_COMMIT,
            "built_at": BUILD_DATE,
            "gemini_configured": gem.configured,
            "offline": settings.offline,
            "public_profile": settings.public_profile,  # About me and the public page (SHOGAI_PUBLIC_PROFILE)
            "feedback": feedback.enabled,  # the quick form and usage counts (SHOGAI_FEEDBACK_URL; off offline)
            "updates": updates.enabled,  # the app updates itself (SHOGAI_UPDATE_URL; off offline)
            "models": {
                "analyze": settings.model_analyze,  # video, audio and papers: always Gemini
                "notes": settings.local_model if settings.uses_local("text") else settings.model_analyze,
                "image": settings.local_model if settings.uses_local("image")
                else settings.model_vision if settings.vision_api_key else settings.model_analyze,
                # On Local the app merges profiles itself (filing.py): no model to name.
                "synthesize": None if settings.uses_local("synthesize") else settings.model_synthesize,
                "advisor": settings.local_model if settings.uses_local("advisor") else settings.model_advisor,
            },
            "providers": {job: settings.provider_for(job) for job in LOCAL_JOBS},
            "local_llm_url": settings.local_llm_url if any(settings.uses_local(j) for j in LOCAL_JOBS) else None,
            "language": settings.language,
            "keep_media": settings.keep_media,
            "data_dir": str(settings.data_dir),
            "people": len(store.list_people()),
            "desktop": settings.desktop,  # the macOS app: it offers its setup screen while the model is missing
            "local_model": await run_in_threadpool(runner.download.state),  # ready | downloading | missing | …
        }

    # --------------------------------------------------------------- feedback
    # The quick form and opt-in usage counts (feedback.py). Without a feedback service (SHOGAI_FEEDBACK_URL=off, or
    # offline mode) every route answers 404 and the UI shows none of it.
    def feedback_on() -> Feedback:
        if not feedback.enabled:
            raise HTTPException(404, "Feedback is off (SHOGAI_FEEDBACK_URL, or offline mode).")
        return feedback

    @app.get("/api/feedback", summary="Whether feedback is on, the user's choice, and whether to show the quick form")
    async def get_feedback(fb: Feedback = Depends(feedback_on)):
        return await run_in_threadpool(fb.snapshot)

    @app.put("/api/feedback/consent", summary="Allow or stop feedback; stopping clears what was not sent yet")
    async def put_feedback_consent(body: FeedbackConsent, fb: Feedback = Depends(feedback_on)):
        await run_in_threadpool(fb.set_consent, body.allow)
        return await run_in_threadpool(fb.snapshot)

    @app.post("/api/feedback/shown", summary="The quick form was shown (sent or closed)")
    async def feedback_shown(fb: Feedback = Depends(feedback_on)):
        await run_in_threadpool(fb.mark_shown)
        return {"ok": True}

    @app.post("/api/feedback", summary="Send a quick-form answer (kept and sent later if the service can't be reached)")
    async def post_feedback(body: FeedbackRating, fb: Feedback = Depends(feedback_on)):
        try:
            rating_id = await run_in_threadpool(fb.add_rating, body.rating, body.chips, body.text)
        except ConsentRequired:
            raise HTTPException(409, "Feedback is not allowed: turn it on in Settings first.")
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        await fb.send_pending(attempts=1)
        return {"sent": not fb.waiting(rating_id)}

    @app.post("/api/feedback/page", summary="Count a page view by its route template (only with consent)")
    async def feedback_page(body: FeedbackPage, fb: Feedback = Depends(feedback_on)):
        if body.template not in FEEDBACK_VOCAB["pages"]:
            raise HTTPException(422, f"Unknown page template {body.template!r}.")
        return {"counted": await run_in_threadpool(fb.count_page, body.template)}

    @app.delete("/api/feedback/sent", summary="Ask the feedback service to delete everything this app sent")
    async def delete_feedback_sent(fb: Feedback = Depends(feedback_on)):
        try:
            return {"deleted": await fb.delete_sent()}
        except FeedbackUnavailable as exc:
            raise HTTPException(502, str(exc))

    # ---------------------------------------------------------------- updates
    # The app's own updates (updates.py). Everywhere else every route answers 404 and the UI shows none of it.
    # Downloading and restarting take a JSON body, so a website open in the user's browser can't trigger them: the
    # browser asks this server first (CORS), and it says no.
    def updates_on() -> Updates:
        if not updates.enabled:
            raise HTTPException(404, "Only the installed app updates itself, and not in offline mode or with "
                                     "SHOGAI_UPDATE_URL=off.")
        return updates

    @app.get("/api/update", summary="Whether a newer version is out, and how far its download is")
    async def get_update(up: Updates = Depends(updates_on)):
        return await run_in_threadpool(up.snapshot)

    @app.put("/api/update/auto", summary="Turn the daily check for a new version on or off")
    async def put_update_auto(body: UpdateAuto, up: Updates = Depends(updates_on)):
        await run_in_threadpool(up.set_auto, body.auto)
        return await run_in_threadpool(up.snapshot)

    @app.post("/api/update/check", summary="Look for a new version now")
    async def check_for_update(up: Updates = Depends(updates_on)):
        try:
            await run_in_threadpool(up.check)
        except UpdateError as exc:
            raise HTTPException(502, str(exc)) from exc
        return await run_in_threadpool(up.snapshot)

    @app.post("/api/update/download", summary="Download this version (continues a stopped download) and check it")
    async def download_update(body: UpdateVersion, up: Updates = Depends(updates_on)):
        try:
            await run_in_threadpool(up.start_download, body.version)
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await run_in_threadpool(up.snapshot)

    @app.delete("/api/update/download", summary="Stop the download; the next one continues where it stopped")
    async def stop_update_download(up: Updates = Depends(updates_on)):
        await run_in_threadpool(up.stop_download)
        return await run_in_threadpool(up.snapshot)

    @app.post("/api/update/restart", summary="Close the app, install the downloaded version and open it")
    async def restart_to_update(body: UpdateVersion, up: Updates = Depends(updates_on)):
        running = sum(not job.finished for job in jobs.list())
        if running:
            raise HTTPException(409, f"Shōgai is still working on {running} job{'s' if running > 1 else ''}. Update "
                                     "when it is done.")
        try:
            await run_in_threadpool(up.restart, body.version)
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await run_in_threadpool(up.snapshot)

    @app.post("/api/update/installer", summary="Show the downloaded installer, where the app can't replace itself")
    async def open_update_installer(body: UpdateVersion, up: Updates = Depends(updates_on)):
        try:
            await run_in_threadpool(up.open_installer, body.version)
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await run_in_threadpool(up.snapshot)

    @app.post("/api/update/seen", summary="The user has seen that the app was updated")
    async def update_seen(up: Updates = Depends(updates_on)):
        await run_in_threadpool(up.seen)
        return await run_in_threadpool(up.snapshot)

    # ----------------------------------------------------------------- models
    @app.get("/api/models", summary="Which model runs each AI job, and whether Gemini and the local model are ready")
    async def get_models():
        return await model_choices.snapshot(settings, runner)

    @app.put("/api/models", summary="Switch jobs between Gemini and the local model (null = back to .env)")
    async def put_models(body: ModelsBody):
        try:
            await run_in_threadpool(settings.choices.update, body.providers)
        except model_choices.ChoiceError as exc:
            raise HTTPException(422, str(exc)) from exc
        if settings.desktop:  # the macOS app: a job switched to Local starts the model now, as it would at launch
            outcome = await run_in_threadpool(runner.autostart)
            logging.getLogger("shogai").warning("Local model: %s", outcome)
        return await model_choices.snapshot(settings, runner)

    @app.post("/api/models/local/start", summary="(Re)start the local model with this context size (tokens)")
    async def start_local_model(body: LocalStartBody):
        try:
            await run_in_threadpool(runner.start, body.context)
        except RunnerError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await model_choices.snapshot(settings, runner)

    @app.get("/api/models/local/download", summary="How far the local model's download is")
    async def local_model_download():
        return await run_in_threadpool(runner.download.status)

    @app.post("/api/models/local/download", summary="Download the local model (resumes a partial download)")
    async def download_local_model():
        if runner.port is None:
            raise HTTPException(409, runner.unavailable())
        try:
            await run_in_threadpool(runner.download.start)
        except (DownloadError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return await model_choices.snapshot(settings, runner)

    @app.delete("/api/models/local/download", summary="Pause the download; the next one continues where it stopped")
    async def pause_local_model_download():
        await run_in_threadpool(runner.download.stop)
        return await model_choices.snapshot(settings, runner)

    @app.post("/api/models/local/stop", summary="Stop the local model (frees its memory)")
    async def stop_local_model():
        try:
            await run_in_threadpool(runner.stop)
        except RunnerError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await model_choices.snapshot(settings, runner)

    def app_keys() -> AppKeys:
        if settings.app_keys is None:
            raise HTTPException(404, "From source, the Gemini key is GEMINI_API_KEY in backend/.env; the Mac app keeps "
                                     "its key on this page.")
        return settings.app_keys

    @app.put("/api/models/gemini-key", summary="Mac app: save the Gemini API key in the keychain")
    async def put_gemini_key(body: GeminiKeyBody):
        keys = app_keys()
        try:
            await run_in_threadpool(keys.set_gemini, body.key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeychainError as exc:
            raise HTTPException(500, str(exc)) from exc
        logging.getLogger("shogai").warning("Gemini API key saved in the keychain.")
        return await model_choices.snapshot(settings, runner)

    @app.delete("/api/models/gemini-key", summary="Mac app: remove the Gemini API key from the keychain")
    async def delete_gemini_key():
        keys = app_keys()
        try:
            await run_in_threadpool(keys.remove_gemini)
        except KeychainError as exc:
            raise HTTPException(500, str(exc)) from exc
        logging.getLogger("shogai").warning("Gemini API key removed from the keychain.")
        return await model_choices.snapshot(settings, runner)

    @app.delete("/api/models", summary="Forget the switches: every job follows .env again")
    async def reset_models():
        await run_in_threadpool(settings.choices.reset)
        return await model_choices.snapshot(settings, runner)

    # ------------------------------------------------------------------ usage
    @app.get("/api/usage")
    async def token_usage(limit: int = 200, since: str | None = None):
        """Token usage per model, task, day and hour, plus the most recent calls (newest first).

        `since` (ISO 8601) keeps only calls from that moment on.
        """
        start = None
        if since:
            try:
                start = datetime.fromisoformat(since)
            except ValueError:
                raise HTTPException(422, "since must be an ISO 8601 date-time.")
        return await asyncio.to_thread(usage.summary, settings.usage_log_path, max(0, min(limit, 5000)), start)

    @app.get("/api/usage.csv")
    async def token_usage_csv():
        path = settings.usage_log_path
        if not path.exists():
            raise HTTPException(404, "No model calls logged yet.")
        return FileResponse(path, media_type="text/csv", filename="token_usage.csv")

    # ----------------------------------------------------------------- people
    @app.get("/api/people")
    async def list_people():
        return [p.to_summary() for p in store.list_people()]

    @app.post("/api/people", status_code=201)
    async def create_person(body: PersonCreate):
        return person_view(store.create(body.name, body.relationship, body.aliases, body.tags))

    @app.get("/api/people/{slug}")
    def get_person(slug: str):
        return person_view(store.get(slug))

    @app.put("/api/people/{slug}")
    async def update_person(slug: str, body: RawUpdate):
        return person_view(store.write_raw(slug, body.markdown))

    @app.patch("/api/people/{slug}/properties")
    async def update_properties(slug: str, body: PropertiesPatch):
        return person_view(store.update_properties(slug, body.model_dump(exclude_unset=True)))

    @app.put("/api/people/{slug}/aliases")
    async def set_aliases(slug: str, body: AliasesUpdate):
        """Replace the nicknames; they are tidied, and the person's own name is left out."""
        return person_view(store.set_aliases(slug, body.aliases))

    @app.put("/api/people/{slug}/intention")
    def put_intention(slug: str, body: IntentionWrite):
        """Save the user's intention for this relationship (people/<slug>/intention.md); empty removes it."""
        return person_view(store.set_intention(slug, body.markdown))

    @app.post("/api/people/{slug}/follow-ups", status_code=201)
    def add_follow_up(slug: str, body: FollowUpCreate):
        """Add a check-in or a promise to people/<slug>/follow-ups.md; marks the person for follow-up."""
        person, added = store.add_follow_up(slug, kind=body.kind, title=body.title, day=body.date.isoformat(),
                                            start=body.start, end=body.end, note=body.note)
        return {**person_view(person), "added": added.to_dict()}

    @app.patch("/api/people/{slug}/follow-ups/{item_id}")
    def update_follow_up(slug: str, item_id: str, body: FollowUpPatch):
        """Tick a follow-up off (or reopen it). The last open one done clears the follow-up mark."""
        return person_view(store.set_follow_up_done(slug, item_id, body.done))

    @app.delete("/api/people/{slug}/follow-ups/{item_id}")
    def delete_follow_up(slug: str, item_id: str):
        return person_view(store.delete_follow_up(slug, item_id))

    @app.delete("/api/people/{slug}")
    async def delete_person(slug: str):
        trash = store.delete(slug)
        return {"deleted": slug, "moved_to": str(trash)}

    @app.post("/api/people/{slug}/rebuild", status_code=202)
    async def rebuild_person(slug: str):
        require_gemini("synthesize")
        person = store.get(slug)
        job = jobs.create("rebuild", slug, person.name, f"Rebuild {person.name}'s profile")
        job.task = asyncio.create_task(pipeline.rebuild(job, slug))
        return job.snapshot()

    @app.get("/api/people/{slug}/sources")
    async def list_sources(slug: str):
        return [r.to_dict() for r in store.list_sources(slug)]

    @app.get("/api/people/{slug}/sources/{source_id}")
    def get_source(slug: str, source_id: str):
        record, markdown = store.get_source(slug, source_id)
        return {**record.to_dict(), "markdown": markdown, "links": resources.links(markdown)}

    @app.get("/api/people/{slug}/sources/{source_id}/observations")
    async def get_observations(slug: str, source_id: str):
        record, markdown = store.get_source(slug, source_id)
        return {
            "source": record.to_dict(),
            "observations": [o.model_dump() for o in parse_observations(markdown)],
            "corrected": corrected_on(markdown),
        }

    @app.put("/api/people/{slug}/sources/{source_id}/observations")
    def put_observations(slug: str, source_id: str, body: ObservationsWrite):
        """Replace the observations of a source note with the user's corrected list (undoable)."""
        change = corrector.set_observations(slug, source_id, body.observations)
        record, markdown = store.get_source(slug, source_id)
        return {
            "source": record.to_dict(),
            "observations": [o.model_dump() for o in parse_observations(markdown)],
            "corrected": corrected_on(markdown),
            "change": change.to_event()["change"] if change else None,
        }

    @app.delete("/api/people/{slug}/sources/{source_id}")
    async def delete_source(slug: str, source_id: str):
        record, _ = store.get_source(slug, source_id)
        store.trash_source(slug, record.id)
        return {"deleted": record.id}

    @app.get("/api/people/{slug}/media")
    async def list_media(slug: str):
        return store.list_media(slug)

    @app.get("/api/people/{slug}/media/{name}")
    async def get_media(slug: str, name: str, preview: bool = False):
        """The stored original. With ?preview=1, a HEIC / HEIF photo comes as PNG, which every browser shows."""
        path = store.media_file(slug, name)
        if preview and heic.is_heic(path.name):
            try:
                png = await heic.preview(path, settings.data_dir / ".cache" / "previews" / slug, settings)
                return FileResponse(png, media_type="image/png")
            except heic.HeicError as exc:
                logging.getLogger("shogai").warning("No PNG preview for a HEIC photo: %s", exc)
        return FileResponse(path)

    @app.delete("/api/people/{slug}/media/{name}")
    def delete_media(slug: str, name: str):
        """Move a stored original and the source notes made from it to data/.trash."""
        result = store.trash_media(slug, name)
        return {k: v for k, v in result.items() if k != "trashed"}

    # ----------------------------------------------------------------- search
    @app.get("/api/search")
    def search_notes(q: str = Query("", max_length=200), limit: int = Query(8, ge=1, le=50)):
        """The notes (profiles and sources) that mention every word of `q`, accents optional; one hit per note."""
        return {"query": q, "results": store.search_notes(q, limit)}

    # ----------------------------------------------------------------- ingest
    @app.post("/api/ingest", status_code=202)
    async def ingest(
        person: str = Form(...),
        thoughts: str = Form(""),
        thoughts_note: str = Form(""),
        links: str = Form("[]"),
        manifest: str = Form("[]"),
        files: list[UploadFile] = File(default=[]),
    ):
        require_gemini("text", "image", "synthesize")
        target = store.get(person)
        try:
            manifest_list = json.loads(manifest or "[]")
            link_list = json.loads(links or "[]")
            assert isinstance(manifest_list, list) and isinstance(link_list, list)
        except (json.JSONDecodeError, AssertionError):
            raise HTTPException(400, "manifest and links must be JSON arrays.")

        files = [f for f in files if f.filename]
        # Validate everything before touching the disk.
        kinds = []
        for i, upload in enumerate(files):
            spec = manifest_list[i] if i < len(manifest_list) and isinstance(manifest_list[i], dict) else {}
            fk = detect_kind(upload.filename or "", upload.content_type, spec.get("kind"))
            if fk.is_text and (upload.size or 0) > MAX_TEXT_FILE_BYTES:
                raise HTTPException(400, f"{upload.filename} is larger than 8 MB; split it or upload a PDF instead.")
            recorded = fk.kind == "audio" and spec.get("recorded") is True
            kinds.append((upload, fk, str(spec.get("note") or "").strip(), recorded))
        parsed_links = []
        for link in link_list:
            if isinstance(link, str):
                link = {"url": link}
            url = str((link or {}).get("url") or "").strip()
            if url:
                parsed_links.append((url, link_kind(url, link.get("kind")), str(link.get("note") or "").strip()))
        if not thoughts.strip() and not kinds and not parsed_links:
            raise HTTPException(400, "Nothing to consume: add a note, a file or a link.")

        items: list[Item] = []
        cleanup: list[Path] = []
        counter = 0

        def next_id() -> str:
            nonlocal counter
            counter += 1
            return f"i{counter}"

        if thoughts.strip():
            item = Item(id=next_id(), kind="text", label="Personal thoughts", text=thoughts.strip(),
                        note=thoughts_note.strip())
            if settings.keep_media:  # keep the raw note too, so later scans (e.g. the library) can read it
                dest = store.new_media_path(target.slug, "thoughts.md")
                atomic_write(dest, thoughts.strip() + "\n")
                item.media, item.original = f"media/{dest.name}", "thoughts.md"
            items.append(item)
        for upload, fk, note, recorded in kinds:
            name = upload.filename or "upload"
            if settings.keep_media:
                dest = store.new_media_path(target.slug, name)
                media_rel = f"media/{dest.name}"
            else:
                tmp_root.mkdir(parents=True, exist_ok=True)
                dest = Path(tempfile.mkstemp(dir=tmp_root, suffix="-" + safe_filename(name))[1])
                media_rel = None
                cleanup.append(dest)
            await run_in_threadpool(_copy_upload, upload, dest)
            item = Item(id=next_id(), kind=fk.kind, label=name, note=note, path=dest, mime_type=fk.mime_type,
                        original=name, media=media_rel, recorded=recorded)
            if fk.is_text:
                item.text = dest.read_text(encoding="utf-8", errors="replace")
                item.path = None
            items.append(item)
        for url, kind, note in parsed_links:
            items.append(Item(id=next_id(), kind=kind, label=url, url=url, note=note))

        job = jobs.create("ingest", target.slug, target.name, f"Consume {len(items)} source(s) for {target.name}")
        job.task = asyncio.create_task(pipeline.run(job, IngestRequest(slug=target.slug, items=items, cleanup=cleanup)))
        return job.snapshot()

    # ------------------------------------------------------------------ graph
    @app.get("/api/graph")
    async def get_graph():
        return await run_in_threadpool(circle)

    @app.post("/api/graph/link")
    async def link_graph():
        """Add the links found in everyone's notes and profiles to their References sections."""
        result = await run_in_threadpool(link_people, store)
        return {**result, "graph": await run_in_threadpool(circle)}

    # -------------------------------------------------------------- resources
    @app.get("/api/resources")
    def list_resources():
        """Your own resources (data/resources/*.md), the last edited first."""
        return [r.to_summary() for r in resources.list()]

    @app.post("/api/resources", status_code=201)
    def create_resource(body: ResourceWrite):
        return resources.view(resources.create(body.name, body.url, body.markdown))

    @app.get("/api/resources/{slug}")
    def get_resource(slug: str):
        """A resource with its note, where the note's [[links]] lead, and which resources link to it."""
        return resources.view(slug)

    @app.put("/api/resources/{slug}")
    def update_resource(slug: str, body: ResourceWrite):
        """Save a resource. A new name is also put in the [[links]] of the notes that link to it."""
        return resources.view(resources.update(slug, body.name, body.url, body.markdown))

    @app.get("/api/resources/{slug}/file")
    def get_resource_file(slug: str):
        """The resource's PDF or Markdown file, to show in the browser (Markdown as plain text)."""
        file = resources.file(slug)
        kind = "application/pdf" if file.kind == "pdf" else "text/plain; charset=utf-8"
        return FileResponse(file.path, media_type=kind, filename=file.name, content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.put("/api/resources/{slug}/file")
    def put_resource_file(slug: str, file: UploadFile):
        """Keep a PDF or .md file with a resource; the one it had goes to the trash."""
        resources.attach(slug, file.filename or "", file.file)
        return resources.view(slug)

    @app.delete("/api/resources/{slug}/file")
    def delete_resource_file(slug: str):
        resources.detach(slug)
        return resources.view(slug)

    @app.delete("/api/resources/{slug}")
    def delete_resource(slug: str):
        return {"deleted": slug, "moved_to": str(resources.delete(slug))}

    # ---------------------------------------------------------------- library
    @app.get("/api/library")
    async def get_library():
        return await run_in_threadpool(library.snapshot)

    @app.post("/api/library/scan", status_code=202)
    async def scan_library(force: bool = False):
        require_gemini("library")
        running = next((j for j in jobs.list() if j.kind == "library" and not j.finished), None)
        if running:
            return running.snapshot()
        job = jobs.create("library", "", "Library", "Scan notes for academic resources")
        job.task = asyncio.create_task(library.scan(job, force=force))
        return job.snapshot()

    # ------------------------------------------------------------------- jobs
    @app.get("/api/jobs")
    async def list_jobs():
        return [j.snapshot() for j in jobs.list()]

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        return job.snapshot(with_events=True)

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, since: int = 0):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        last_id = request.headers.get("last-event-id", "")
        start = int(last_id) + 1 if last_id.isdigit() else since
        if job.finished and start >= len(job.events):
            return Response(status_code=204)  # tells EventSource to stop reconnecting

        async def stream():
            async for idx, event in job.stream(start):
                if await request.is_disconnected():
                    break
                yield ": ping\n\n" if event is None else sse(event, idx)

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ------------------------------------------------------------------- chat
    @app.post("/api/chat")
    async def chat(body: ChatRequest):
        require_gemini("advisor")
        messages = [m.model_dump() for m in body.messages]

        async def stream():
            try:
                async for event in advisor.chat(messages, body.focus):
                    yield sse(event)
            except Exception as exc:  # noqa: BLE001
                yield sse({"type": "error", "message": friendly_error(exc)})

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ------------------------------------------------------------ review chat
    @app.post("/api/people/{slug}/review")
    async def review_chat(slug: str, body: ReviewRequest):
        require_gemini("review")
        store.get(slug)
        messages = [m.model_dump() for m in body.messages]

        async def stream():
            try:
                async for event in corrector.chat(slug, messages, body.sources):
                    yield sse(event)
            except Exception as exc:  # noqa: BLE001
                yield sse({"type": "error", "message": friendly_error(exc)})

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.post("/api/corrections/{change_id}/undo")
    def undo_correction(change_id: str):
        change = corrector.undo(change_id)
        return change.to_event()["change"]

    # ---------------------------------------------------- about me (public)
    def public_profile_on() -> None:
        """404 while the public profile is off: About me, the public notes' routes and /llms.txt are not there."""
        if not settings.public_profile:
            raise HTTPException(404, PUBLIC_PROFILE_OFF)

    public_only = [Depends(public_profile_on)]

    # The public routes also live here, so the public page can be tried on localhost (/ask.html).
    app.include_router(public_router(folder, relay_url, ask), dependencies=public_only)

    @app.get("/llms.txt", include_in_schema=False, dependencies=public_only)
    def llms_txt():
        return PlainTextResponse(folder.llms_txt(relay_url()))

    @app.get("/api/me", dependencies=public_only)
    def get_me():
        public = public_server.status() if public_server else {
            "enabled": False, "running": False, "local_url": None, "url": settings.public_url, "error": None,
        }
        return {
            "owner": folder.owner(),
            "folder": str(folder.root),
            "files": [f.summary() for f in folder.files(include_drafts=True)],
            "public": public,
            "ask": ask.status() if ask else None,  # questions visitors asked the AI today
        }

    @app.get("/api/me/files/{path:path}", dependencies=public_only)
    def get_public_file(path: str):
        return folder.read(path, include_drafts=True).to_dict(raw=True)

    @app.put("/api/me/files/{path:path}", dependencies=public_only)
    def put_public_file(path: str, body: PublicFileWrite):
        return folder.write(path, body.markdown).to_dict(raw=True)

    @app.delete("/api/me/files/{path:path}", dependencies=public_only)
    def delete_public_file(path: str):
        trash = folder.delete(path)
        return {"deleted": path, "moved_to": str(trash)}

    # --------------------------------------------------------------- requests
    @app.get("/api/requests")
    def list_requests(status: str | None = None):
        if status and status not in REQUEST_STATUSES:
            raise HTTPException(400, f"status must be one of: {', '.join(REQUEST_STATUSES)}")
        records = queue.list()
        matches = circle_matches(store.list_people())
        return {
            "counts": queue.counts(records),
            "requests": [
                {**r.to_owner(), "key_label": relay.state.label(r.key_id), "match": matches.get(slugify(r.name))}
                for r in records if not status or r.status == status
            ],
        }

    @app.get("/api/requests/counts")
    def count_requests():
        """How many requests wait for a reply (the sidebar polls this)."""
        return queue.counts(queue.list())

    @app.post("/api/requests/{request_id}/reply")
    async def reply_request(request_id: str, body: ReplyBody):
        if body.publish and not settings.public_profile:  # refused before anything is saved or sent
            raise HTTPException(409, f"{PUBLIC_PROFILE_OFF} There are no public notes to add this reply to.")
        record = await run_in_threadpool(queue.reply, request_id, body.message, body.ai)
        published = None
        if body.publish:
            published = (await run_in_threadpool(folder.add_faq, record.question, record.reply, record.ai)).path
        relay_error = await relay.send_answer(record.id)  # the next sync retries when this fails
        return {**queue.get(record.id).to_owner(), "published": published, "relay_error": relay_error}

    @app.post("/api/requests/{request_id}/decline")
    async def decline_request(request_id: str, body: DeclineBody | None = None):
        record = await run_in_threadpool(queue.decline, request_id, body.message if body else "", bool(body and body.ai))
        relay_error = await relay.send_answer(record.id)
        return {**queue.get(record.id).to_owner(), "relay_error": relay_error}

    @app.post("/api/requests/{request_id}/draft")
    async def draft_request_reply(request_id: str, body: DraftBody | None = None):
        require_gemini("reply")
        record = await run_in_threadpool(queue.get, request_id)
        try:
            text = await draft_reply(gem, settings, folder, record, body.instructions if body else "")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, friendly_error(exc))
        return {"draft": text}

    @app.delete("/api/requests/{request_id}")
    async def delete_request(request_id: str):
        record = queue.get(request_id)
        trash = await run_in_threadpool(queue.delete, request_id)
        await relay.forget_request(record.relay_id)  # deleted on the relay too
        return {"deleted": request_id, "moved_to": str(trash)}

    # ------------------------------------------------------------------ relay
    @app.get("/api/relay")
    def get_relay():
        return relay.state.view()

    @app.post("/api/relay/connect")
    async def connect_relay(body: RelayConnect):
        return await relay.connect(body.server, body.code)

    @app.post("/api/relay/disconnect")
    async def disconnect_relay():
        warning = await relay.disconnect()
        return {**relay.state.view(), "warning": warning}

    @app.post("/api/relay/keys", status_code=201)
    async def create_relay_key(body: RelayKeyCreate):
        key = await relay.create_key(body.label)
        return {"key": {"id": key.id, "label": key.label, "key": key.key, "created": key.created},
                "relay": relay.state.view()}

    @app.delete("/api/relay/keys/{key_id}")
    async def revoke_relay_key(key_id: str):
        await relay.revoke_key(key_id)
        return relay.state.view()

    @app.post("/api/relay/sync")
    async def sync_relay():
        return await relay.sync()

    # -------------------------------------------------------- built frontend
    dist = settings.frontend_dist
    if (dist / "index.html").is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        page_headers = {"Content-Security-Policy": privacy.CONTENT_SECURITY_POLICY}  # loads from here only

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str):
            if full_path.startswith("api/") or (full_path == "ask.html" and not settings.public_profile):
                raise HTTPException(404, "Not found")
            candidate = (dist / full_path).resolve()
            if full_path and candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate, headers=page_headers)
            return FileResponse(dist / "index.html", headers=page_headers)

    return app


def _copy_upload(upload: UploadFile, dest: Path) -> None:
    """Write an upload via a hidden temp file, so an interrupted copy never leaves a partial file."""
    upload.file.seek(0)
    tmp = dest.with_name(f".{dest.name}.part")
    with tmp.open("wb") as out:
        shutil.copyfileobj(upload.file, out, length=1024 * 1024)
    os.replace(tmp, dest)


app = create_app()


def _exit_with_parent() -> None:
    """The macOS app passes its pid in SHOGAI_PARENT_PID. If the app ends without stopping this server (a crash,
    kill -9), stop as on Ctrl-C instead of running on with nobody to quit it."""
    parent = int(os.environ.get("SHOGAI_PARENT_PID", "0") or 0)
    if not parent:
        return

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        logging.getLogger("shogai").warning("The app that started this server is gone: stopping.")
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def run() -> None:
    import uvicorn

    settings = load_settings()
    _exit_with_parent()
    # The app (SHOGAI_DESKTOP) logs no request lines, which name people (/api/people/<name>), nor exception messages,
    # which can quote a note (privacy.py); and it does not wait for the UI's open event streams on quit: its window
    # is already gone.
    if settings.desktop:
        privacy.log_uncaught_exceptions()
    uvicorn.run("shogai.main:app", host=settings.host, port=settings.port, access_log=not settings.desktop,
                log_config=privacy.app_log_config() if settings.desktop else uvicorn.config.LOGGING_CONFIG,
                timeout_graceful_shutdown=5 if settings.desktop else None)
