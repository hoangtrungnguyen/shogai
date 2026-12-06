"""Image analysis through an OpenAI-compatible vision model (e.g. Qwen on ofox.ai).

Used instead of Gemini for images when SHOGAI_VISION_API_KEY is set. Structured
output is requested as JSON (schema in the prompt, plus `response_format` when
the endpoint accepts it) and validated with the same pydantic schema Gemini uses.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import TypeVar

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from . import usage
from .config import Settings
from .gemini import GeminiError, _strip_fences

T = TypeVar("T", bound=BaseModel)

# Data-URL images are sent inline; most OpenAI-compatible gateways cap a request around 20 MB.
MAX_IMAGE_BYTES = 14 * 1024 * 1024

_clients: dict[tuple[str, str], AsyncOpenAI] = {}


def _client(settings: Settings) -> AsyncOpenAI:
    if not settings.vision_api_key:
        raise GeminiError("SHOGAI_VISION_API_KEY is not set.")
    key = (settings.vision_base_url, settings.vision_api_key)
    if key not in _clients:
        _clients[key] = AsyncOpenAI(
            base_url=settings.vision_base_url,
            api_key=settings.vision_api_key,
            timeout=5 * 60,
            max_retries=3,
        )
    return _clients[key]


def _friendly(exc: openai.APIError, model: str) -> str:
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        return f"Vision API rejected the key ({status}). Check SHOGAI_VISION_API_KEY in backend/.env."
    if status == 429:
        return "Vision API rate limit or quota exceeded (429). Wait a moment and try again."
    if status == 404:
        return f"Vision model '{model}' not found (404). Check SHOGAI_MODEL_VISION."
    return f"Vision API error {status or ''}: {getattr(exc, 'message', None) or exc}".strip()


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
    client = _client(settings)
    model = settings.model_vision
    json_schema = schema.model_json_schema()
    system_msg = (
        f"{system}\n\nReply with ONE JSON object only — no prose, no code fences — that matches this JSON Schema:\n"
        f"{json.dumps(json_schema, ensure_ascii=False)}"
    )
    messages: list[dict] = [
        {"role": "system", "content": system_msg},
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": image_url}},
                {"type": "text", "text": prompt},
            ],
        },
    ]
    response_formats: list[dict | None] = [
        {"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": json_schema}},
        {"type": "json_object"},
        None,
    ]

    async def ask(msgs: list[dict]) -> str:
        nonlocal response_formats
        while True:
            fmt = response_formats[0]
            started = time.monotonic()
            try:
                kwargs = {"response_format": fmt} if fmt else {}
                resp = await client.chat.completions.create(model=model, messages=msgs, **kwargs)
            except Exception as exc:
                usage.record(settings.usage_log_path, provider="vision", model=model, task=task,
                             duration_s=time.monotonic() - started, error=exc)
                if not isinstance(exc, openai.APIError):
                    raise
                if isinstance(exc, openai.BadRequestError) and fmt is not None and len(response_formats) > 1:
                    # Endpoint doesn't support this response_format: step down to a simpler one.
                    response_formats = response_formats[1:]
                    continue
                raise GeminiError(_friendly(exc, model)) from exc
            usage.record(settings.usage_log_path, provider="vision", model=model, task=task,
                         tokens=usage.openai_tokens(getattr(resp, "usage", None)), duration_s=time.monotonic() - started)
            choice = resp.choices[0] if resp.choices else None
            text = choice.message.content if choice and choice.message else None
            if not text:
                reason = choice.finish_reason if choice else "no choices"
                raise GeminiError(f"Vision model returned no content ({reason}).")
            return text

    text = await ask(messages)
    try:
        return schema.model_validate_json(_strip_fences(text))
    except (ValidationError, json.JSONDecodeError) as first:
        # One repair round: show the model its output and the validation error.
        retry = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": f"That JSON did not match the schema: {first}. Reply with the corrected JSON object only."},
        ]
        text = await ask(retry)
        try:
            return schema.model_validate_json(_strip_fences(text))
        except (ValidationError, json.JSONDecodeError) as exc:
            raise GeminiError(f"Vision model returned malformed JSON: {exc}") from exc
