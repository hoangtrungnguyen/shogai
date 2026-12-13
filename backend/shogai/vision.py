"""Image analysis through a hosted OpenAI-compatible vision model (e.g. Qwen on ofox.ai).

Used instead of Gemini for images when SHOGAI_VISION_API_KEY is set. The requests go through the shared client in
local_llm.py: JSON schema in the prompt plus ``response_format`` (stepping down when the endpoint refuses it), the
answer repaired and validated with the same pydantic schema Gemini uses, and every call in the usage log as "vision".
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import TypeVar

from openai import AsyncOpenAI
from pydantic import BaseModel

from . import local_llm
from .config import Settings, offline_message
from .gemini import GeminiError

T = TypeVar("T", bound=BaseModel)

# Data-URL images are sent inline; most OpenAI-compatible gateways cap a request around 20 MB.
MAX_IMAGE_BYTES = 14 * 1024 * 1024


def endpoint(settings: Settings) -> local_llm.Endpoint:
    if settings.offline:
        raise GeminiError(offline_message("the vision model"))
    if not settings.vision_api_key:
        raise GeminiError("SHOGAI_VISION_API_KEY is not set.")
    return local_llm.Endpoint(provider="vision", name="The vision model", base_url=settings.vision_base_url,
                              api_key=settings.vision_api_key, model=settings.model_vision,
                              log_model=settings.model_vision, local=False, max_retries=3,
                              key_env="SHOGAI_VISION_API_KEY", model_env="SHOGAI_MODEL_VISION")


def _client(settings: Settings) -> AsyncOpenAI:
    return local_llm.client_for(endpoint(settings))


async def image_data_url(path: Path, mime_type: str) -> str:
    size = path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise GeminiError(f"Image is too large for the vision model ({size / 1024 / 1024:.1f} MB; max 14 MB).")
    data = await asyncio.to_thread(path.read_bytes)
    return f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}"


async def analyze_structured(
    settings: Settings,
    *,
    image_url: str,
    prompt: str,
    system: str,
    schema: type[T],
    task: str = "image",
) -> T:
    """Ask the vision model about one image and return a validated `schema` instance."""
    ep = endpoint(settings)  # first: it refuses in offline mode and without a key
    return await local_llm.structured(settings, prompt=prompt, schema=schema, system=system, task=task,
                                      image_url=image_url, client=_client(settings), max_tokens=None, endpoint=ep)
