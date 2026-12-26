"""The feedback service's HTTP API (FastAPI).

One image, two Cloud Run services, picked with SHOGAI_FEEDBACK_ROLE:
- ingest (public): Shōgai apps post quick-form ratings and weekly usage counts here, and ask for their own data to be
  deleted. Requests are small (8 KB at most), checked against vocab.json, and limited per address (slowapi).
- admin (private, Cloud Run IAM): the page that shows them, and CSV exports. Reached with `gcloud run services proxy`
  (admin.sh), so it has no password of its own.

Nothing here logs a request body; an install id travels in a header, never in a path, so request logs never hold it.

Run from source: `uv run shogai-feedback` (needs Firestore: the emulator, or a project with credentials).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from . import __version__
from .settings import Settings
from .store import FeedbackStore

HERE = Path(__file__).resolve().parent
VOCAB: dict[str, Any] = json.loads((HERE / "vocab.json").read_text(encoding="utf-8"))
CHIPS = [chip["id"] for chip in VOCAB["chips"]]
CHIP_LABELS = {chip["id"]: chip["label"] for chip in VOCAB["chips"]}
EARLIEST_WEEK = date(2025, 1, 1)
ADMIN_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; "
             "frame-ancestors 'none'")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

HexId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}$")]
Count = Annotated[int, Field(ge=0, le=1_000_000)]


def clean(text: str) -> str:
    return _CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _known(values: dict[str, Any], vocab: str) -> dict[str, Any]:
    allowed = set(VOCAB[vocab])
    return {k: v for k, v in values.items() if k in allowed}


# ----------------------------------------------------------------- bodies
class RatingIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rating_id: HexId  # made by the app; a resend carries the same one
    install_id: HexId  # a random id the app made when its user allowed feedback
    rating: int = Field(strict=True, ge=1, le=5)
    chips: list[str] = Field(default_factory=list, max_length=20)
    text: str = Field(default="", max_length=1000)
    app_version: Version
    platform: str = Field(default="", max_length=80)

    @field_validator("chips")
    @classmethod
    def _chips(cls, chips: list[str]) -> list[str]:
        picked = set(chips)
        return [chip for chip in CHIPS if chip in picked]  # unknown ones dropped, vocab order, no repeats

    @field_validator("text", "platform")
    @classmethod
    def _clean(cls, text: str) -> str:
        return clean(text)


class UsageIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    install_id: HexId
    week_start: date
    app_version: Version
    platform: str = Field(default="", max_length=80)
    pages: dict[str, Count] = Field(default_factory=dict)  # route templates, never paths
    jobs: dict[str, dict[str, Count]] = Field(default_factory=dict)  # kind -> outcome -> count
    model_calls: dict[str, dict[str, Count]] = Field(default_factory=dict)  # task -> provider -> count

    @field_validator("week_start")
    @classmethod
    def _week(cls, day: date) -> date:
        if not EARLIEST_WEEK <= day <= datetime.now(timezone.utc).date() + timedelta(days=1):
            raise ValueError("week_start out of range")
        return day

    @field_validator("platform")
    @classmethod
    def _clean(cls, text: str) -> str:
        return clean(text)

    @field_validator("pages")
    @classmethod
    def _pages(cls, pages: dict[str, int]) -> dict[str, int]:
        return {k: v for k, v in _known(pages, "pages").items() if v}

    @field_validator("jobs")
    @classmethod
    def _jobs(cls, jobs: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        kept = {kind: {k: v for k, v in _known(outcomes, "outcomes").items() if v}
                for kind, outcomes in _known(jobs, "jobs").items()}
        return {kind: outcomes for kind, outcomes in kept.items() if outcomes}

    @field_validator("model_calls")
    @classmethod
    def _calls(cls, calls: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        kept = {task: {k: v for k, v in _known(providers, "providers").items() if v}
                for task, providers in _known(calls, "tasks").items()}
        return {task: providers for task, providers in kept.items() if providers}


# ------------------------------------------------------------- middleware
class BodyLimit:
    """Refuse a request with a body over `limit` bytes, judged by Content-Length, before anything reads it."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        status, detail = None, None
        if length is None:
            status, detail = 411, "Content-Length required."
        elif not length.isdigit():
            status, detail = 400, "Bad Content-Length."
        elif int(length) > self.limit:
            status, detail = 413, f"Too large: at most {self.limit} bytes."
        if status is None:
            return await self.app(scope, receive, send)
        return await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


def client_key(trust_forwarded: bool):
    """The address a rate limit counts by. On Cloud Run the caller's address is the last X-Forwarded-For entry
    (anything before it the caller may have written)."""

    def key(request: Request) -> str:
        if trust_forwarded:
            last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
            if last:
                return last
        return request.client.host if request.client else "unknown"

    return key


# ------------------------------------------------------------------ admin
def _csv_safe(value: Any) -> Any:
    """A cell a spreadsheet will not run as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _stamp(value: Any) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if isinstance(value, datetime) else ""


RATING_COLUMNS = ["received_at", "rating_id", "install_id", "rating", "chips", "text", "app_version", "platform"]
USAGE_COLUMNS = ["received_at", "install_id", "week_start", "week", "app_version", "platform", "total_pages",
                 "total_jobs", "total_errors", "total_model_calls", "pages", "jobs", "model_calls"]


def csv_rows(rows: Iterator[dict[str, Any]], collection: str) -> Iterator[str]:
    columns = RATING_COLUMNS if collection == "ratings" else USAGE_COLUMNS
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        out = []
        for column in columns:
            value = row.get(column)
            if column == "received_at":
                value = _stamp(value)
            elif column == "chips":
                value = ";".join(value or [])
            elif isinstance(value, dict):
                value = json.dumps(value, sort_keys=True)
            out.append(_csv_safe("" if value is None else value))
        writer.writerow(out)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue()


# -------------------------------------------------------------------- app
def make_store(settings: Settings) -> FeedbackStore:
    from google.cloud import firestore

    return FeedbackStore(firestore.Client(project=settings.project, database=settings.database),
                         settings.collection_prefix)


def create_app(settings: Settings | None = None, store: FeedbackStore | None = None) -> FastAPI:
    settings = settings or Settings()
    store = store or make_store(settings)
    app = FastAPI(title="Shōgai feedback", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.store = store

    @app.get("/health")
    def health():
        return {"ok": True, "role": settings.role, "version": __version__}

    if settings.role == "ingest":
        app.include_router(ingest_router(settings, store, app))
        app.add_middleware(BodyLimit, limit=settings.max_body)
    else:
        app.include_router(admin_router(store))
    return app


def ingest_router(settings: Settings, store: FeedbackStore, app: FastAPI) -> APIRouter:
    limiter = Limiter(key_func=client_key(settings.trust_forwarded), storage_uri="memory://")
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    limited = limiter.shared_limit(settings.rate_limit, scope="ingest")
    router = APIRouter()

    @router.post("/api/ratings")
    @limited
    def post_rating(request: Request, body: RatingIn):
        store.put_rating(body.model_dump())
        return {"ok": True}

    @router.post("/api/usage")
    @limited
    def post_usage(request: Request, body: UsageIn):
        store.put_usage(body.model_dump(mode="json"))
        return {"ok": True}

    @router.delete("/api/installs")
    @limited
    def delete_install(request: Request, x_install_id: Annotated[str, Header()]):
        if not re.fullmatch(r"[0-9a-f]{32}", x_install_id):
            raise HTTPException(422, "X-Install-Id: 32 hexadecimal characters.")
        return {"deleted": store.delete_install(x_install_id)}

    return router


def admin_router(store: FeedbackStore) -> APIRouter:
    templates = Jinja2Templates(directory=HERE / "templates")
    router = APIRouter()
    headers = {"Content-Security-Policy": ADMIN_CSP, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

    @router.get("/", response_class=HTMLResponse)
    def page(request: Request):
        overall = store.overall()
        chips = store.chip_counts(CHIPS)
        ratings = store.latest_ratings(50)
        for rating in ratings:
            rating["when"] = _stamp(rating.get("received_at"))
            rating["chip_labels"] = [CHIP_LABELS.get(c, c) for c in rating.get("chips", [])]
        return templates.TemplateResponse(request, "admin.html", {
            "overall": overall,
            "versions": store.by_version(),
            "chips": [{"label": CHIP_LABELS[c], "count": chips[c]} for c in CHIPS],
            "weekly": store.weekly(datetime.now(timezone.utc).date()),
            "ratings": ratings,
        }, headers=headers)

    @router.get("/export.csv")
    def export(collection: Literal["ratings", "usage"] = Query("ratings")):
        return StreamingResponse(
            csv_rows(store.stream(collection), collection), media_type="text/csv; charset=utf-8",
            headers={**headers, "Content-Disposition": f'attachment; filename="shogai-{collection}.csv"'})

    return router


def run() -> None:
    """`shogai-feedback`: serve on SHOGAI_FEEDBACK_HOST:SHOGAI_FEEDBACK_PORT, or Cloud Run's $PORT."""
    import uvicorn

    settings = Settings()
    port = int(os.environ.get("PORT") or settings.port)
    uvicorn.run(create_app(settings), host=settings.host, port=port, proxy_headers=False)


if __name__ == "__main__":
    run()
