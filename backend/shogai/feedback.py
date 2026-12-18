"""Feedback (TSK-009.10): an in-app quick form and weekly usage counts, sent to the developer's feedback service
(feedback/, on Google Cloud Run) only once the user allows it.

- Asked on first use: consent is None until the user picks Allow or Don't allow. Nothing is counted or sent unless it
  is True; turning it off (Don't allow, or the switch on the Settings page) clears what was counted or written and not
  sent yet.
- What goes: quick-form answers (a rating 1-5, chips, optional text of at most 1000 characters) and, once a week,
  counts of pages by route template (never the path: /people/<slug> names a person), of AI jobs by kind and outcome,
  and of model calls by task and provider; each with the app version, the platform and a random install id made on
  Allow. Every count key must be in the vocabulary (feedback_vocab.json, the same as the service's
  feedback/shogai_feedback/vocab.json); anything else is not counted. Never people, names, notes, files, questions,
  answers, keys, slugs or paths.
- State: data/settings/feedback.json (written with store.atomic_write): consent, the install id, when the quick form
  was shown, this week's counts, and an outbox of ratings and weeks not sent yet.
- The backend sends, not the UI: the UI's Content-Security-Policy lets it talk to its own server only (privacy.py).
  A rating goes at once; an APScheduler job at startup and every 6 hours sends whatever waits, with tenacity retrying.
  A failure keeps everything for the next run, and its log line says nothing about what was in it.
- Offline mode (SHOGAI_OFFLINE) and SHOGAI_FEEDBACK_URL=off turn the feature off: no routes, no counts, no sends.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
import random
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from .config import VERSION, Settings
from .store import atomic_write

log = logging.getLogger("shogai")

FEEDBACK_FILE = Path("settings") / "feedback.json"
VOCAB: dict[str, Any] = json.loads((Path(__file__).with_name("feedback_vocab.json")).read_text(encoding="utf-8"))
CHIPS = [chip["id"] for chip in VOCAB["chips"]]
PROMPTS_PER_WEEK = 2  # the quick form shows at most twice in 7 days…
PROMPT_GAP = timedelta(hours=24)  # …never twice within a day…
PROMPT_CHANCE = 0.3  # …and only on some checks, so it comes at random
SEND_EVERY_HOURS = 6
TIMEOUT = 10.0


class ConsentRequired(Exception):
    """The user has not allowed feedback."""


class FeedbackUnavailable(Exception):
    """The feedback service could not be reached, or refused."""


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def platform_name(desktop: bool) -> str:
    """macOS 15.3 · app, Linux 6.10 · docker, … (no host name, no user name)."""
    mac = platform.mac_ver()[0]
    system = f"macOS {mac}" if mac else f"{platform.system()} {platform.release()}".strip()
    build = "app" if desktop else "docker" if Path("/.dockerenv").exists() else "source"
    return f"{system} · {build}"[:80]


def _empty_counts() -> dict[str, dict]:
    return {"pages": {}, "jobs": {}, "model_calls": {}}


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500 or exc.response.status_code == 429
    return isinstance(exc, httpx.TransportError)


def _rejected(exc: BaseException) -> bool:
    """The service will never take this payload (it failed its checks): sending it again is pointless."""
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (400, 413, 422)


class Feedback:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None, rng: random.Random | None = None,
                 retry_wait: Any = None):
        self.url = None if settings.offline else settings.feedback_url
        self.path = settings.data_dir / FEEDBACK_FILE
        self.platform = platform_name(settings.desktop)
        self._transport = transport
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._rng = rng or random.Random()
        self._wait = retry_wait if retry_wait is not None else wait_exponential(multiplier=2, min=2, max=30)
        self._lock = threading.RLock()
        self._sending = asyncio.Lock()
        self._scheduler: Any = None
        self._state = self._load()

    # ------------------------------------------------------------------ state
    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @property
    def consent(self) -> bool | None:
        return self._state["consent"]

    @property
    def install_id(self) -> str | None:
        return self._state["install_id"]

    def _load(self) -> dict[str, Any]:
        state: dict[str, Any] = {"consent": None, "install_id": None, "decided_at": None, "shown": [],
                                 "week_start": None, "counts": _empty_counts(), "outbox": [], "usage_outbox": [],
                                 "last_rating_sent": None, "last_usage_sent": None}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state  # no file yet: nothing decided
        if isinstance(saved, dict):
            for key in state:
                if key in saved:
                    state[key] = saved[key]
        if state["consent"] not in (None, True, False):
            state["consent"] = None
        return state

    def _save(self) -> None:
        atomic_write(self.path, json.dumps(self._state, indent=2, ensure_ascii=False) + "\n")

    def _today(self) -> date:
        return self._clock().astimezone().date()

    # ---------------------------------------------------------------- consent
    def set_consent(self, allow: bool) -> None:
        with self._lock:
            now = self._clock()
            self._state["consent"] = allow
            self._state["decided_at"] = now.isoformat(timespec="seconds")
            if allow:
                self._state["install_id"] = self._state["install_id"] or uuid.uuid4().hex
                self._state["week_start"] = monday(self._today()).isoformat()
            else:  # keep the install id, so Delete what I've sent still finds what went before
                self._state.update(week_start=None, counts=_empty_counts(), outbox=[], usage_outbox=[], shown=[])
            self._save()

    # ------------------------------------------------------------ quick form
    def _recent_shows(self, now: datetime) -> list[datetime]:
        shown = []
        for stamp in self._state["shown"]:
            try:
                when = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                continue
            if timedelta(0) <= now - when < timedelta(days=7):
                shown.append(when)
        return shown

    def prompt_due(self, now: datetime | None = None, rng: random.Random | None = None) -> bool:
        """Show the quick form now? Only with consent, fewer than 2 times in 7 days, not within 24 hours, and then
        only on some checks (PROMPT_CHANCE)."""
        if not self.enabled or self.consent is not True:
            return False
        now = now or self._clock()
        with self._lock:
            shown = self._recent_shows(now)
        if len(shown) >= PROMPTS_PER_WEEK or (shown and now - max(shown) < PROMPT_GAP):
            return False
        return (rng or self._rng).random() < PROMPT_CHANCE

    def mark_shown(self, now: datetime | None = None) -> None:
        now = now or self._clock()
        with self._lock:
            if self.consent is not True:
                return
            self._state["shown"] = [t.isoformat(timespec="seconds") for t in self._recent_shows(now)] + [
                now.isoformat(timespec="seconds")]
            self._save()

    def add_rating(self, rating: int, chips: list[str], text: str) -> str:
        """Put a quick-form answer in the outbox; its id. ValueError for an unknown chip or a rating out of range."""
        if not 1 <= rating <= 5:
            raise ValueError("The rating is 1 to 5.")
        unknown = [chip for chip in chips if chip not in CHIPS]
        if unknown:
            raise ValueError(f"Unknown chip(s): {', '.join(unknown)}")
        with self._lock:
            if self.consent is not True:
                raise ConsentRequired()
            rating_id = uuid.uuid4().hex
            self._state["outbox"].append({
                "rating_id": rating_id, "install_id": self.install_id, "rating": rating,
                "chips": [chip for chip in CHIPS if chip in chips], "text": text.strip()[:1000],
                "app_version": VERSION, "platform": self.platform,
            })
            self._save()
        return rating_id

    def waiting(self, rating_id: str) -> bool:
        """Is this rating still in the outbox (not sent yet)?"""
        with self._lock:
            return any(r.get("rating_id") == rating_id for r in self._state["outbox"])

    # --------------------------------------------------------------- counting
    def count_page(self, template: str) -> bool:
        """Count a page view by its route template (`person`, never `/people/<slug>`)."""
        return template in VOCAB["pages"] and self._bump("pages", template)

    def count_job(self, kind: str, status: str) -> bool:
        return kind in VOCAB["jobs"] and status in VOCAB["outcomes"] and self._bump("jobs", kind, status)

    def count_model_call(self, task: str, provider: str) -> bool:
        return task in VOCAB["tasks"] and provider in VOCAB["providers"] and self._bump("model_calls", task, provider)

    def _bump(self, *keys: str) -> bool:
        with self._lock:
            if not self.enabled or self.consent is not True:
                return False
            self._roll_week()
            node = self._state["counts"]
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = node.get(keys[-1], 0) + 1
            try:
                self._save()
            except OSError:
                log.warning("Feedback: could not save the usage counts.")
            return True

    def _roll_week(self) -> bool:
        """When a new week has begun, move the last one's counts to the outbox. True if anything changed."""
        this_week = monday(self._today()).isoformat()
        started = self._state["week_start"]
        if started == this_week:
            return False
        counts = self._state["counts"]
        if started and any(counts.values()):
            self._state["usage_outbox"].append({
                "install_id": self.install_id, "week_start": started, "app_version": VERSION,
                "platform": self.platform, **counts,
            })
        self._state["week_start"], self._state["counts"] = this_week, _empty_counts()
        return True

    # ---------------------------------------------------------------- sending
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.url or "", transport=self._transport, timeout=TIMEOUT,
                                 headers={"User-Agent": f"Shogai/{VERSION}"})

    async def _call(self, client: httpx.AsyncClient, method: str, path: str, attempts: int, **kwargs) -> httpx.Response:
        async for attempt in AsyncRetrying(stop=stop_after_attempt(attempts), wait=self._wait,
                                           retry=retry_if_exception(_retryable), reraise=True):
            with attempt:
                response = await client.request(method, path, **kwargs)
                response.raise_for_status()
        return response

    async def send_pending(self, attempts: int = 3) -> dict[str, int]:
        """Send the ratings and weeks waiting in the outbox, each removed once the service has it. Never runs without
        consent. How many of each went."""
        sent = {"ratings": 0, "usage": 0}
        if not self.enabled or self.consent is not True:
            return sent
        async with self._sending:  # one sender at a time: nothing goes twice
            with self._lock:
                if self._roll_week():
                    self._save()
                ratings, weeks = list(self._state["outbox"]), list(self._state["usage_outbox"])
            if not ratings and not weeks:
                return sent
            try:
                async with self._client() as client:
                    for item, path, box, key, stamp in (
                        *[(r, "/api/ratings", "outbox", "rating_id", "last_rating_sent") for r in ratings],
                        *[(w, "/api/usage", "usage_outbox", "week_start", "last_usage_sent") for w in weeks],
                    ):
                        if self.consent is not True:  # turned off meanwhile: what waited is gone already
                            break
                        accepted = True
                        try:
                            await self._call(client, "POST", path, attempts, json=item)
                        except httpx.HTTPStatusError as exc:
                            if not _rejected(exc):
                                raise
                            accepted = False
                            log.warning("Feedback: the service refused an item (HTTP %d); dropped it.",
                                        exc.response.status_code)
                        with self._lock:
                            self._state[box] = [i for i in self._state[box] if i.get(key) != item[key]]
                            if accepted:
                                self._state[stamp] = self._clock().isoformat(timespec="seconds")
                            self._save()
                        if accepted:
                            sent["ratings" if box == "outbox" else "usage"] += 1
            except httpx.HTTPError as exc:
                status = f" {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else ""
                log.warning("Feedback: could not send (%s%s); kept for the next try.", type(exc).__name__, status)
        return sent

    async def delete_sent(self) -> int:
        """Ask the service to delete everything this install sent, and drop what waits here. How many it deleted."""
        if not self.enabled:
            raise FeedbackUnavailable("Feedback is off.")
        install_id = self.install_id
        if not install_id:
            return 0
        try:
            async with self._client() as client:
                response = await self._call(client, "DELETE", "/api/installs", 2, headers={"X-Install-Id": install_id})
        except httpx.HTTPError as exc:
            log.warning("Feedback: could not ask the service to delete (%s).", type(exc).__name__)
            raise FeedbackUnavailable("The feedback service could not be reached. Try again when you're online.") from exc
        with self._lock:
            self._state.update(outbox=[], usage_outbox=[], counts=_empty_counts())
            self._save()
        deleted = response.json().get("deleted", 0)
        return deleted if isinstance(deleted, int) else 0

    # -------------------------------------------------------------- scheduler
    def start(self) -> None:
        """Send what waits at startup and every 6 hours (does nothing without consent). Call inside the event loop."""
        if not self.enabled or self._scheduler is not None:
            return
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        self._scheduler = AsyncIOScheduler(timezone=timezone.utc)
        self._scheduler.add_job(self.send_pending, "interval", hours=SEND_EVERY_HOURS, id="feedback-send",
                                next_run_time=datetime.now(timezone.utc), coalesce=True, max_instances=1)
        self._scheduler.start()

    def stop(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None

    # ---------------------------------------------------------------- the API
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            state = self._state
            return {
                "enabled": self.enabled,
                "consent": state["consent"],
                "install_id": state["install_id"],
                "prompt_due": self.prompt_due(),
                "chips": VOCAB["chips"],
                "waiting": len(state["outbox"]) + len(state["usage_outbox"]),
                "last_sent": max(filter(None, [state["last_rating_sent"], state["last_usage_sent"]]), default=None),
                "service": self.url,
            }
