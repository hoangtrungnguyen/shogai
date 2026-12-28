"""Which provider runs each AI job, as chosen on the Models page (data/settings/models.json).

A saved choice wins over SHOGAI_PROVIDER / SHOGAI_PROVIDER_<JOB> in .env; a job without one follows .env.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import httpx

from .config import LOCAL_JOBS, PROVIDERS, Settings
from .store import atomic_write

CHOICES_FILE = Path("settings") / "models.json"

# job -> (name on the page, what it does)
JOB_INFO: dict[str, tuple[str, str]] = {
    "text": ("Notes & links", "Analyses typed notes, text files and web pages you consume"),
    "image": ("Photos", "Analyses photos and screenshots"),
    "synthesize": ("Profile merging", "Merges new source notes into each person's profile. On Local, the app files each "
                   "observation under its heading itself: no AI rewrites the profile"),
    "advisor": ("Advisor chat", "Answers your questions about the people in your circle"),
    "review": ("Review chat", "Corrects a profile after a consume"),
    "library": ("Resources scan", "Finds papers and books mentioned in your notes"),
    "reply": ("Reply drafts", "Drafts answers to the questions people send you through your relay, and answers visitors "
              "on your public page when SHOGAI_PUBLIC_ASK is on"),
    "flags": ("Green flags", "Reads everything about a person: traits, likely behaviour, what to do next"),
}
ALWAYS_GEMINI = ["Videos", "Audio and voice memos", "Papers (with fact-check)", "PDF and Word documents"]


class ChoiceError(ValueError):
    pass


class ModelChoices:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._providers: dict[str, str] = {}
        self._context: int | None = None  # the local model's context size last picked on the Models page
        self._live_context: int | None = None  # what the running local model reports (not saved)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                saved = data.get("providers", {})
                self._providers = {j: p for j, p in saved.items() if j in LOCAL_JOBS and p in PROVIDERS}
                context = (data.get("local") or {}).get("context")
                self._context = context if isinstance(context, int) and context > 0 else None
        except (OSError, ValueError, AttributeError):
            pass  # no file yet, or unreadable: follow .env

    def local_context(self) -> int | None:
        return self._live_context or self._context

    def saved_context(self) -> int | None:
        return self._context

    def set_live_context(self, tokens: int | None) -> None:
        self._live_context = tokens

    def set_context(self, tokens: int) -> None:
        with self._lock:
            self._context = tokens
            self._write()

    def _write(self) -> None:
        data: dict[str, Any] = {"providers": self._providers}
        if self._context:
            data["local"] = {"context": self._context}
        atomic_write(self.path, json.dumps(data, indent=2) + "\n")

    def get(self, job: str) -> str | None:
        return self._providers.get(job)

    def saved(self) -> dict[str, str]:
        return dict(self._providers)

    def update(self, changes: dict[str, str | None]) -> None:
        """Set providers per job; None clears a job's choice (back to .env)."""
        for job, provider in changes.items():
            if job not in LOCAL_JOBS:
                raise ChoiceError(f"Unknown job {job!r}; jobs: {', '.join(LOCAL_JOBS)}")
            if provider is not None and provider not in PROVIDERS:
                raise ChoiceError(f"Unknown provider {provider!r}; use {' or '.join(PROVIDERS)}")
        with self._lock:
            merged = dict(self._providers)
            for job, provider in changes.items():
                if provider is None:
                    merged.pop(job, None)
                else:
                    merged[job] = provider
            previous, self._providers = self._providers, merged
            try:
                self._write()
            except OSError:
                self._providers = previous
                raise

    def reset(self) -> None:
        self.update({job: None for job in LOCAL_JOBS})


def gemini_model(settings: Settings, job: str) -> str:
    if job == "image" and settings.vision_api_key:
        return settings.model_vision
    if job == "synthesize":
        return settings.model_synthesize
    if job in ("advisor", "review", "reply", "flags"):
        return settings.model_advisor
    return settings.model_analyze


async def local_status(settings: Settings, transport: Any = None) -> dict[str, Any]:
    """Is the local model running? Which model, and can it see images? (Two quick calls to llama-server.)"""
    out: dict[str, Any] = {"url": settings.local_llm_url, "name": settings.local_model, "reachable": False,
                           "model": None, "vision": None, "context": None, "error": None}
    base = settings.local_llm_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=2, transport=transport) as client:
            resp = await client.get(f"{base}/models")
            resp.raise_for_status()
            data = resp.json()
            models = data.get("data") or data.get("models") or []
            out["reachable"] = True
            out["model"] = (models[0].get("id") or models[0].get("name")) if models else None
            props = await client.get(f"{base.removesuffix('/v1')}/props")
            if props.status_code == 200:
                info = props.json()
                out["vision"] = bool((info.get("modalities") or {}).get("vision"))
                n_ctx = (info.get("default_generation_settings") or {}).get("n_ctx")
                out["context"] = n_ctx if isinstance(n_ctx, int) and n_ctx > 0 else None
    except (httpx.HTTPError, ValueError) as exc:
        out["error"] = ("Not running. Start it with ./scripts/local-llm.sh" if isinstance(exc, httpx.ConnectError)
                        else f"{type(exc).__name__}: {exc}")
    if settings.choices is not None:  # prompts follow the size of the model that is actually running
        settings.choices.set_live_context(out["context"])
    out["context"] = settings.local_context
    return out


async def snapshot(settings: Settings, runner: Any = None, transport: Any = None) -> dict[str, Any]:
    saved = settings.choices.saved() if settings.choices is not None else {}
    jobs = []
    for job in LOCAL_JOBS:
        label, description = JOB_INFO[job]
        if job == "reply" and settings.outbound_client:
            description = ("Drafts of your replies go through your own server (SHOGAI_OUTBOUND_CLIENT). This switch is "
                           "only for visitors' questions on your public page")
        provider = settings.provider_for(job)
        jobs.append({
            "job": job,
            "label": label,
            "description": description,
            "provider": provider,
            "default": settings.env_provider_for(job),
            "saved": job in saved,
            "model": settings.local_model if provider == "local" else gemini_model(settings, job),
            "gemini_model": gemini_model(settings, job),
            # photos may go to another cloud vision model (SHOGAI_VISION_API_KEY) instead of Gemini
            "cloud_ready": not settings.offline and (
                bool(settings.vision_api_key) if job == "image" and settings.vision_api_key
                else bool(settings.gemini_key)),
        })
    return {
        "jobs": jobs,
        "gemini": _gemini(settings),
        "offline": settings.offline,  # SHOGAI_OFFLINE: cloud jobs fail until switched to local
        "local": await _local(settings, runner, transport),
        "always_gemini": ALWAYS_GEMINI,
    }


def _gemini(settings: Settings) -> dict[str, Any]:
    key = settings.gemini_key
    keys = settings.app_keys
    return {
        "configured": bool(key),
        "model": settings.model_analyze,
        "key_source": settings.gemini_key_source,  # "app" (saved on this page), "env" (GEMINI_API_KEY) or None
        "key_hint": f"…{key[-4:]}" if key and len(key) >= 20 else None,  # enough to tell keys apart, never the key
        "key_editable": keys is not None,  # the macOS app: the key is set here, kept in the keychain
        "key_error": keys.error if keys is not None else None,
    }


async def _local(settings: Settings, runner: Any, transport: Any) -> dict[str, Any]:
    status = await local_status(settings, transport)
    if runner is not None:
        status.update(runner.state())
        status["starting"] = status["started_here"] and not status["reachable"]
    status["saved_context"] = settings.choices.saved_context() if settings.choices is not None else None
    return status
