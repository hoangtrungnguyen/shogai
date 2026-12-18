"""The service's settings, from SHOGAI_FEEDBACK_* environment variables (pydantic-settings)."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SHOGAI_FEEDBACK_", extra="ignore")

    # One image, two Cloud Run services: "ingest" (public: the apps post here) or "admin" (private: the admin page).
    role: Literal["ingest", "admin"] = "ingest"
    # The Google Cloud project. None: the Firestore client finds it (Cloud Run's metadata server, or
    # GOOGLE_CLOUD_PROJECT); the emulator needs one.
    project: str | None = None
    database: str = "(default)"
    # Put in front of each collection's name; the tests give each run its own.
    collection_prefix: str = ""
    max_body: int = 8 * 1024  # bytes; larger requests are refused before they are read
    rate_limit: str = "30/hour"  # per client address, over the ingest routes together
    # Cloud Run's front end puts the caller's address last in X-Forwarded-For; trust it there only.
    trust_forwarded: bool = False
    host: str = "127.0.0.1"
    port: int = 8091
