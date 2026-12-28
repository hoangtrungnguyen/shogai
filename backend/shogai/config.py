"""Runtime settings for Shōgai, read from backend/.env and the environment."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, replace
from typing import Any
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent

# backend/.env is the source of truth for this app. override=True so that a
# GEMINI_API_KEY exported globally in the user's shell (possibly stale or for a
# different project) does not silently shadow the key configured for Shōgai.
load_dotenv(BACKEND_DIR / ".env", override=True)
# The macOS app records its build (commit, date) here, as scripts/docker.sh does with environment variables.
load_dotenv(PROJECT_DIR / "build-info.env", override=False)


# Programs shipped inside the macOS app (Contents/Resources/app/bin): heic2png and llama-server. A source checkout has
# no bin/ folder; there the copies on PATH are used, as before.
BUNDLED_BIN = PROJECT_DIR / "bin"


def bundled_program(name: str) -> Path | None:
    """The app's own copy of a program, or None outside the macOS app."""
    path = BUNDLED_BIN / name
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


PROVIDERS = ("gemini", "local")
# Jobs the local model can take over (SHOGAI_PROVIDER_<JOB>). Video, audio, papers and PDF/Word documents
# always go to Gemini: the local model reads text and images only.
LOCAL_JOBS = ("text", "image", "synthesize", "advisor", "review", "library", "reply", "flags")


def offline_message(service: str) -> str:
    """The error every blocked cloud call gives while SHOGAI_OFFLINE is on."""
    return (f"Offline mode is on (SHOGAI_OFFLINE=1), so nothing is sent to {service}. Switch this job to Local on the "
            "Models page, or turn offline mode off in backend/.env and restart.")


def missing_key_message(in_app: bool) -> str:
    """The error for a Gemini call without a key: the macOS app (`in_app`) keeps its key on the Models page, a source
    checkout in backend/.env."""
    if in_app:
        return "No Gemini API key yet: add yours on the Models page, or switch the job to Local there."
    return "GEMINI_API_KEY is not set. Add it to backend/.env and restart the server."


def rejected_key_message(code: object) -> str:
    if _env_bool("SHOGAI_DESKTOP", False):
        return f"Gemini rejected the API key ({code}). Check the key on the Models page."
    return f"Gemini rejected the API key ({code}). Check GEMINI_API_KEY in backend/.env."


def _provider(name: str, default: str) -> str:
    value = _env(name, default).lower()
    if value not in PROVIDERS:
        # Fail loudly: a typo must not quietly send personal notes to the cloud.
        raise ValueError(f"{name}={value!r}: use one of {', '.join(PROVIDERS)}")
    return value


def _resolve_dir(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path.resolve()


def _read_version() -> str:
    try:
        return (PROJECT_DIR / "VERSION").read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


# The developer's feedback service (feedback/, on Google Cloud Run): where ratings and weekly usage counts go once the
# user allows it (shogai/feedback.py). SHOGAI_FEEDBACK_URL overrides it; "off" removes the feature. Its public
# (ingest) service in project shogai-feedback, asia-southeast1 (feedback/deploy-gcp.sh).
DEFAULT_FEEDBACK_URL = "https://shogai-feedback-858028414121.asia-southeast1.run.app"


# Where the app looks for a newer version (shogai/updates.py): a file signed by the developer, beside the DMG and the
# Ubuntu package of the latest GitHub release (scripts/publish-release.sh, scripts/publish-ubuntu.sh). SHOGAI_UPDATE_URL
# overrides it; "off" removes the feature.
DEFAULT_UPDATE_URL = ("https://github.com/hoangtrungnguyen/shogai/releases/latest/download/"
                      + ("update-ubuntu.json" if sys.platform == "linux" else "update.json"))


def _service_url(name: str, default: str) -> str | None:
    """The address of a service of the developer's, or None when the variable says "off"."""
    value = _env(name, default)
    if value.lower() in {"off", "0", "false", "no", "none"}:
        return None
    return value.rstrip("/") or None


# Release version: the VERSION file at the repo root (copied into the Docker image).
# Docker builds also record the git commit and build time (see scripts/docker.sh).
VERSION = _read_version()
BUILD_COMMIT = os.environ.get("SHOGAI_COMMIT", "").strip() or None
BUILD_DATE = os.environ.get("SHOGAI_BUILD_DATE", "").strip() or None


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None
    gemini_api_version: str
    model_analyze: str
    model_synthesize: str
    model_advisor: str
    vision_api_key: str | None  # set -> images go to an OpenAI-compatible vision model instead of Gemini
    vision_base_url: str
    model_vision: str
    analyze_thinking: str
    synthesize_thinking: str
    advisor_thinking: str
    data_dir: Path
    keep_media: bool
    language: str
    frontend_dist: Path
    host: str
    port: int
    shutdown_grace: float  # seconds running jobs get to finish when the server stops
    public_dir: Path | None  # your public notes; None means data_dir/public
    public_host: str  # the public listener: your public notes, read-only
    public_port: int  # 0 turns the public listener off
    public_url: str | None  # the address visitors use (e.g. a tunnel), shown in the app
    relay_poll: float  # seconds between syncs with your Shōgai Relay; 0 = only when you press Sync
    usage_log: Path | None = None  # token-usage CSV; None means data_dir/logs/token_usage.csv
    heic2png: str = ""  # the HEIC -> PNG converter; "" finds it, "off" sends HEIC photos unconverted
    local_llm_url: str = "http://127.0.0.1:8095/v1"  # the local model (./scripts/local-llm.sh)
    local_web: str = "auto"  # internet tools for the local model: "auto" = while online, "off" = never
    offline: bool = False  # SHOGAI_OFFLINE: every cloud call (Gemini, vision API, internet tools) fails instead
    # SHOGAI_PUBLIC_PROFILE: About me and the public page. Off = no public listener (whatever SHOGAI_PUBLIC_PORT
    # says), their routes, /llms.txt and /ask.html answer 404, and the UI hides them. The relay and Requests stay.
    public_profile: bool = True
    # SHOGAI_PUBLIC_ASK: visitors of the public page may ask an AI about you; it reads your public notes only
    # (public_ask.py). Off unless you turn it on: every answer uses your Gemini key or your local model.
    public_ask: bool = False
    # SHOGAI_OUTBOUND_CLIENT: the outbound-client program. When set, reply drafts are written by your own AI, through
    # your outbound-router server (outbound.py), whatever the Models page says. SHOGAI_OUTBOUND_DIR: its key folder.
    outbound_client: str | None = None
    outbound_dir: str | None = None
    public_ask_per_visitor: int = 3  # questions a visitor may ask per day
    public_ask_tokens: int = 10_000  # tokens for all visitors together per day, the notes sent along included
    # SHOGAI_DESKTOP: run by the macOS app (desktop/), which owns this process: start the local model when a job uses
    # it, stop it on exit, and log no request URLs (they carry people's names).
    desktop: bool = False
    local_autostart: str = "auto"  # SHOGAI_LOCAL_LLM_AUTOSTART for the app: auto (when a job uses it) | on | off
    brave_search_key: str | None = None  # web_search providers, first one set wins; else Wikipedia with a contact
    tavily_key: str | None = None
    searxng_url: str | None = None
    wikipedia_lang: str = "en"
    web_contact: str | None = None  # your email or URL in the User-Agent (Wikimedia requires one); never sent unset
    local_model: str = "qwen3.5-0.8b"  # the local model's name in usage logs and source notes
    local_ctx: int = 8192  # its context window (SHOGAI_LOCAL_LLM_CTX, shared with ./scripts/local-llm.sh)
    provider: str = "gemini"  # who runs the AI jobs: "gemini" or "local" (SHOGAI_PROVIDER)
    provider_overrides: tuple[tuple[str, str], ...] = ()  # (job, provider) from SHOGAI_PROVIDER_<JOB>
    # Choices saved on the Models page (shogai.model_choices.ModelChoices); they win over the environment.
    # Shared by every copy of these settings, so a switch applies at once without a restart.
    choices: Any = field(default=None, compare=False, repr=False)
    # The macOS app's Gemini key, saved on the Models page into the keychain (shogai.keychain.AppKeys); it wins over
    # GEMINI_API_KEY. Shared like `choices`, so a new key applies at once. None outside the app.
    app_keys: Any = field(default=None, compare=False, repr=False)
    backup_dir: Path | None = None  # SHOGAI_BACKUP_PATH; None means backups/ beside the data folder's project
    # SHOGAI_FEEDBACK_URL: the feedback service; None (or offline mode) turns the quick form and usage counts off.
    feedback_url: str | None = None
    # SHOGAI_UPDATE_URL: where the macOS or Ubuntu app looks for a newer version; None turns updates off. SHOGAI_UPDATES_DIR (set
    # by the app): where it keeps the download; None means updates/ beside the data folder.
    update_url: str | None = None
    updates_dir: Path | None = None

    def with_overrides(self, **kwargs) -> "Settings":
        return replace(self, **kwargs)

    def provider_for(self, job: str) -> str:
        """'gemini' or 'local' for one of LOCAL_JOBS (the Models page first, then .env); anything else is Gemini's."""
        if job not in LOCAL_JOBS:
            return "gemini"
        chosen = self.choices.get(job) if self.choices is not None else None
        return chosen or self.env_provider_for(job)

    @property
    def local_context(self) -> int:
        """The local model's context window in tokens: what the running server reports, else the size last picked on
        the Models page, else SHOGAI_LOCAL_LLM_CTX. Prompts are sized to it."""
        live = self.choices.local_context() if self.choices is not None else None
        return live or self.local_ctx

    def env_provider_for(self, job: str) -> str:
        """The provider .env and the environment give a job, ignoring the Models page."""
        if job not in LOCAL_JOBS:
            return "gemini"
        return dict(self.provider_overrides).get(job, self.provider)

    @property
    def gemini_key(self) -> str | None:
        """The Gemini API key in use: the one saved in the app, else GEMINI_API_KEY."""
        saved = self.app_keys.gemini if self.app_keys is not None else None
        return saved or self.gemini_api_key

    @property
    def gemini_key_source(self) -> str | None:
        """"app" (saved on the Models page), "env" (GEMINI_API_KEY) or None."""
        if self.app_keys is not None and self.app_keys.gemini:
            return "app"
        return "env" if self.gemini_api_key else None

    @property
    def backups(self) -> Path:
        """Where `python -m shogai import` and `backup` put their archives (scripts/docker.sh uses the same)."""
        return self.backup_dir or PROJECT_DIR / "backups"

    def uses_local(self, job: str) -> bool:
        return self.provider_for(job) == "local"

    @property
    def public_root(self) -> Path:
        return self.public_dir or self.data_dir / "public"

    @property
    def usage_log_path(self) -> Path:
        return self.usage_log or self.data_dir / "logs" / "token_usage.csv"


def load_settings() -> Settings:
    key = (
        os.environ.get("SHOGAI_GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or ""
    ).strip()
    return Settings(
        gemini_api_key=key or None,
        # The Gemini Developer API keys of the newer "AQ." format are accepted on
        # v1beta; google-genai >= 3 defaults to v1, so pin it explicitly.
        gemini_api_version=_env("SHOGAI_GEMINI_API_VERSION", "v1beta"),
        model_analyze=_env("SHOGAI_MODEL_ANALYZE", "gemini-flash-latest"),
        model_synthesize=_env("SHOGAI_MODEL_SYNTHESIZE", "gemini-flash-latest"),
        model_advisor=_env("SHOGAI_MODEL_ADVISOR", "gemini-flash-latest"),
        vision_api_key=(os.environ.get("SHOGAI_VISION_API_KEY") or os.environ.get("OFOX_API_KEY") or "").strip() or None,
        vision_base_url=_env("SHOGAI_VISION_BASE_URL", "https://api.ofox.ai/v1"),
        model_vision=_env("SHOGAI_MODEL_VISION", "qwen/qwen3.8-flash"),
        analyze_thinking=_env("SHOGAI_ANALYZE_THINKING", "low"),
        synthesize_thinking=_env("SHOGAI_SYNTHESIZE_THINKING", "medium"),
        advisor_thinking=_env("SHOGAI_ADVISOR_THINKING", "medium"),
        data_dir=_resolve_dir(_env("SHOGAI_DATA_DIR", "data")),
        keep_media=_env_bool("SHOGAI_KEEP_MEDIA", True),
        language=_env("SHOGAI_LANGUAGE", "English"),
        frontend_dist=_resolve_dir(_env("SHOGAI_FRONTEND_DIST", "frontend/dist")),
        host=_env("SHOGAI_HOST", "127.0.0.1"),
        port=int(_env("SHOGAI_PORT", "8000")),
        shutdown_grace=float(_env("SHOGAI_SHUTDOWN_GRACE", "240")),
        public_dir=_resolve_dir(public_dir) if (public_dir := _env("SHOGAI_PUBLIC_DIR", "")) else None,
        public_host=_env("SHOGAI_PUBLIC_HOST", "127.0.0.1"),
        public_port=int(_env("SHOGAI_PUBLIC_PORT", "8001")),
        public_url=_env("SHOGAI_PUBLIC_URL", "").rstrip("/") or None,
        relay_poll=float(_env("SHOGAI_RELAY_POLL", "60")),
        usage_log=_resolve_dir(usage_log) if (usage_log := _env("SHOGAI_USAGE_LOG", "")) else None,
        heic2png=_env("SHOGAI_HEIC2PNG", ""),
        local_llm_url=_env("SHOGAI_LOCAL_LLM_URL", "http://127.0.0.1:8095/v1"),
        local_web=_env("SHOGAI_LOCAL_WEB", "auto").lower(),
        offline=_env_bool("SHOGAI_OFFLINE", False),
        public_profile=_env_bool("SHOGAI_PUBLIC_PROFILE", True),
        public_ask=_env_bool("SHOGAI_PUBLIC_ASK", False),
        outbound_client=str(_resolve_dir(client)) if (client := _env("SHOGAI_OUTBOUND_CLIENT", "")) else None,
        outbound_dir=str(_resolve_dir(folder)) if (folder := _env("SHOGAI_OUTBOUND_DIR", "")) else None,
        public_ask_per_visitor=int(_env("SHOGAI_PUBLIC_ASK_PER_VISITOR", "3")),
        public_ask_tokens=int(_env("SHOGAI_PUBLIC_ASK_TOKENS", "10000")),
        desktop=_env_bool("SHOGAI_DESKTOP", False),
        local_autostart=_env("SHOGAI_LOCAL_LLM_AUTOSTART", "auto").lower(),
        backup_dir=_resolve_dir(backups) if (backups := _env("SHOGAI_BACKUP_PATH", "")) else None,
        feedback_url=_service_url("SHOGAI_FEEDBACK_URL", DEFAULT_FEEDBACK_URL),
        update_url=_service_url("SHOGAI_UPDATE_URL", DEFAULT_UPDATE_URL),
        updates_dir=_resolve_dir(updates) if (updates := _env("SHOGAI_UPDATES_DIR", "")) else None,
        brave_search_key=os.environ.get("BRAVE_SEARCH_API_KEY", "").strip() or None,
        tavily_key=os.environ.get("TAVILY_API_KEY", "").strip() or None,
        searxng_url=os.environ.get("SHOGAI_SEARXNG_URL", "").strip() or None,
        wikipedia_lang=_env("SHOGAI_WIKIPEDIA_LANG", "en"),
        web_contact=os.environ.get("SHOGAI_WEB_CONTACT", "").strip() or None,
        local_model=_env("SHOGAI_LOCAL_LLM_NAME", "qwen3.5-0.8b"),
        local_ctx=int(_env("SHOGAI_LOCAL_LLM_CTX", "8192")),
        provider=_provider("SHOGAI_PROVIDER", "gemini"),
        provider_overrides=tuple(
            (job, _provider(f"SHOGAI_PROVIDER_{job.upper()}", ""))
            for job in LOCAL_JOBS if os.environ.get(f"SHOGAI_PROVIDER_{job.upper()}", "").strip()
        ),
    )
