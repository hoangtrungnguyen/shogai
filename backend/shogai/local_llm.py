"""Client for OpenAI-compatible models: the local model (llama-server from ./scripts/local-llm.sh) and, through
vision.py, a hosted vision model (SHOGAI_VISION_API_KEY). An ``Endpoint`` says which one; the local model is the default.

The backend uses it for the jobs set to the local provider (SHOGAI_PROVIDER=local or SHOGAI_PROVIDER_<JOB>=local):

- ``structured``  JSON that matches a pydantic schema (note and photo analysis, profile merging, library scan),
                  repaired when it comes back fenced, wrapped in prose or cut off (``repair_json``)
- ``text``        plain text (reply drafts)
- ``stream_text`` plain text, streamed piece by piece
- ``tool_chat``   a streaming chat that calls the app's tools (advisor, review), with the same events as
                  ``advisor.tool_chat`` for Gemini
- ``ask``         one question with internet tools while this machine is online (see web_tools.py)

Every call is written to the usage log (provider "local" or "vision").

Try it:  cd backend && uv run python -m shogai.local_llm "What is the weather like in Da Nang in March?"
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import re
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator, TypeVar

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from . import usage
from .config import Settings, load_settings
from .gemini import GeminiError
from .web_tools import WEB_SYSTEM_NOTE, SearchConfig, WebTools

T = TypeVar("T", bound=BaseModel)
log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 4  # small model: a few lookups, then it must answer
MAX_TOKENS = 1024
SESSION_TOKENS = 400_000  # the most the local model writes for one session: one consume, or one scan of the notes
MAX_LIST_ITEMS = 20  # every JSON list is capped: small models otherwise repeat items until the token limit
SHRUNK_TOOL_CHARS = 1500  # tool results are cut to this when the prompt outgrows the context window
MAX_PREFETCH = 2  # links in the question that are read before the model answers
MAX_HISTORY = 20  # chat turns sent to the local model (its context is small)
_LINK = re.compile(r"https?://[^\s<>\"'`)\]]+")

DEFAULT_SYSTEM = "You are a helpful assistant. Reply in the language the user writes in. Be concise."

Executor = Callable[[str, dict[str, Any]], Awaitable[str]]


class ModelError(GeminiError):
    """A user-presentable failure of an OpenAI-compatible model (shown like a Gemini error)."""


class LocalLLMError(ModelError):
    """A user-presentable failure of the local model."""


@dataclass(frozen=True)
class Endpoint:
    """An OpenAI-compatible model the client talks to."""

    provider: str  # in the usage log: "local" or "vision"
    name: str  # in error messages: "The local model"
    base_url: str
    api_key: str
    model: str  # sent with each request
    log_model: str  # in the usage log
    local: bool  # llama-server from ./scripts/local-llm.sh: grammar-constrained JSON, its own error messages
    max_retries: int = 0
    key_env: str = ""  # where the key comes from, for error messages
    model_env: str = ""

    def error(self, message: str) -> ModelError:
        return LocalLLMError(message) if self.local else ModelError(message)


def local_endpoint(settings: Settings) -> Endpoint:
    # llama-server needs no key and serves one model whatever the name; the client library wants both anyway.
    return Endpoint(provider="local", name="The local model", base_url=settings.local_llm_url, api_key="local",
                    model="local", log_model=settings.local_model, local=True)


@dataclass
class ToolStep:
    name: str
    arguments: dict[str, Any]
    result: str


@dataclass
class ChatResult:
    text: str
    steps: list[ToolStep] = field(default_factory=list)


class Session:
    """What the local model may still write for one job. All its JSON answers share it, however many notes there are."""

    def __init__(self, limit: int = SESSION_TOKENS):
        self.limit = limit
        self.written = 0

    @property
    def left(self) -> int:
        return max(0, self.limit - self.written)


_session: ContextVar[Session | None] = ContextVar("shogai_local_session", default=None)


@contextmanager
def session(limit: int = SESSION_TOKENS) -> Iterator[Session]:
    """Everything ``structured`` asks the local model inside shares one limit; a call outside has one of its own."""
    current = Session(limit)
    token = _session.set(current)
    try:
        yield current
    finally:
        _session.reset(token)


_clients: dict[tuple[str, str, int, int], AsyncOpenAI] = {}


def client_for(endpoint: Endpoint) -> AsyncOpenAI:
    """One client per endpoint and event loop: its connection pool belongs to the loop that opened it."""
    try:
        loop = id(asyncio.get_running_loop())
    except RuntimeError:
        loop = 0
    key = (endpoint.base_url, endpoint.api_key, endpoint.max_retries, loop)
    if key not in _clients:
        _clients[key] = AsyncOpenAI(base_url=endpoint.base_url, api_key=endpoint.api_key, timeout=5 * 60,
                                    max_retries=endpoint.max_retries)
    return _clients[key]


def make_client(settings: Settings) -> AsyncOpenAI:
    """The client for the local model."""
    return client_for(local_endpoint(settings))


def web_tools_for(settings: Settings) -> WebTools | None:
    """The local model's internet tools; None when SHOGAI_LOCAL_WEB=off or in offline mode."""
    if settings.local_web == "off" or settings.offline:
        return None
    return WebTools(search=SearchConfig(brave_key=settings.brave_search_key, tavily_key=settings.tavily_key,
                                        searxng_url=settings.searxng_url, wikipedia_lang=settings.wikipedia_lang,
                                        contact=settings.web_contact))


def _shrink_tool_results(messages: list[dict[str, Any]]) -> bool:
    shrunk = False
    for m in messages:
        if m.get("role") == "tool" and len(m.get("content") or "") > SHRUNK_TOOL_CHARS:
            m["content"] = m["content"][:SHRUNK_TOOL_CHARS] + " …(cut to fit the context window)"
            shrunk = True
    return shrunk


def _is_context_overflow(exc: openai.APIStatusError) -> bool:
    """llama-server's "prompt longer than the context" error: the type sits in the error body, not the message."""
    body = exc.body if isinstance(exc.body, dict) else {}
    return ("exceed_context_size" in str(getattr(exc, "type", "") or body.get("type") or "")
            or "exceeds the available context size" in str(exc))


def _too_long(settings: Settings) -> str:
    return (f"Too long for the local model: the request doesn't fit its {settings.local_context:,}-token context. "
            "Raise SHOGAI_LOCAL_LLM_CTX (more RAM) and restart ./scripts/local-llm.sh, or use Gemini for this job.")


def _log(settings: Settings, task: str, started: float, resp: Any = None, error: BaseException | None = None,
         endpoint: Endpoint | None = None) -> None:
    endpoint = endpoint or local_endpoint(settings)
    usage.record(settings.usage_log_path, provider=endpoint.provider, model=endpoint.log_model, task=task,
                 tokens=usage.openai_tokens(getattr(resp, "usage", None)), duration_s=time.monotonic() - started,
                 error=error)


def _describe(endpoint: Endpoint, settings: Settings, exc: openai.APIError) -> str:
    """What went wrong, in words the user can act on."""
    name = endpoint.name
    if isinstance(exc, openai.APIConnectionError):
        if endpoint.local and settings.desktop:
            return f"{name} isn't running. Download or start it on the Models page, or switch this job to Cloud."
        if endpoint.local:
            return f"{name} is not reachable at {endpoint.base_url}. Start it with ./scripts/local-llm.sh"
        return f"{name} is not reachable at {endpoint.base_url}: {exc}"
    if isinstance(exc, openai.BadRequestError):
        if endpoint.local and _is_context_overflow(exc):
            return _too_long(settings)
        if endpoint.local and ("image input is not supported" in str(exc).lower() or "mmproj" in str(exc).lower()):
            return (f"{name} was started without vision. Restart ./scripts/local-llm.sh "
                    "with SHOGAI_LOCAL_LLM_VISION=on (the default).")
        return f"{name} refused the request: {exc}"
    status = getattr(exc, "status_code", None)
    if not endpoint.local:
        key = f" Check {endpoint.key_env} in backend/.env." if endpoint.key_env else ""
        if status in (401, 403):
            return f"{name} rejected the key ({status}).{key}"
        if status == 429:
            return f"{name}: rate limit or quota exceeded (429). Wait a moment and try again."
        if status == 404:
            where = f" Check {endpoint.model_env}." if endpoint.model_env else ""
            return f"{name} '{endpoint.model}' was not found (404).{where}"
    return f"{name} failed{f' ({status})' if status else ''}: {getattr(exc, 'message', None) or exc}"


async def _complete(client: AsyncOpenAI, settings: Settings, messages: list[dict[str, Any]], *, task: str = "chat",
                    max_tokens: int | None = MAX_TOKENS, endpoint: Endpoint | None = None, **kwargs):
    """One completion (or the start of a stream). Too long for the context: cut tool results once and retry."""
    endpoint = endpoint or local_endpoint(settings)
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    for attempt in range(2):
        started = time.monotonic()
        try:
            resp = await client.chat.completions.create(model=endpoint.model, messages=messages, **kwargs)
        except openai.APIError as exc:
            _log(settings, task, started, error=exc, endpoint=endpoint)
            if (isinstance(exc, openai.BadRequestError) and _is_context_overflow(exc) and attempt == 0
                    and _shrink_tool_results(messages)):
                continue
            raise endpoint.error(_describe(endpoint, settings, exc)) from exc
        if not kwargs.get("stream"):
            _log(settings, task, started, resp, endpoint=endpoint)
        return resp
    raise AssertionError("unreachable")


# ------------------------------------------------------------------ structured JSON and text


def plain_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of a pydantic JSON schema without its "title" labels: a small model copies "SourceAnalysis" into the
    title field otherwise. (A property *named* title is a dict, not a string, and stays.)"""
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("title"), str):
                del node["title"]
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


def capped_schema(schema: dict[str, Any], most: int = MAX_LIST_ITEMS) -> dict[str, Any]:
    """A copy of a JSON schema in which every list without a limit takes at most ``most`` items."""
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "array" and "maxItems" not in node:
                node["maxItems"] = most
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


def loop_cut(text: str) -> int | None:
    """Where to cut the answer of a model that repeats itself, or None while it doesn't. The first copy of the passage
    it repeats stays, since that may be the last good part of the answer; the second is left without its end, so that
    ``repair_json`` drops it.

    It repeats when it ends in the same passage three times or more in a row, over at least 240 characters. Passages
    that differ only in their numbers ("2024-06", "2024-07", …) count as the same, over at least 600: a table may
    well have a few such rows.
    """
    if len(text) < 240:
        return None
    tail = text[-_LOOP_WINDOW:]
    for shown, least in ((tail, 240), (re.sub(r"\d", "0", tail), 600)):
        end = len(shown)
        probe = shown[-40:]
        at = shown.rfind(probe, 0, end - 1)
        while at >= 0 and (period := end - len(probe) - at) <= end // 3:
            start = end - period  # how far back the text keeps matching itself one period earlier
            while start > 0 and shown[start - 1] == shown[start - 1 + period]:
                start -= 1
            if end - start >= max(3 * period, least):
                return len(text) - len(tail) + start + 2 * period - 1
            at = shown.rfind(probe, 0, at + len(probe) - 1)
    return None


_LOOP_WINDOW = 4_000  # characters looked at: a repeated passage can be up to a third of it
_LOOP_EVERY = 80  # characters written between two looks

_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)\s*```", re.S)
_LITERAL = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null")


def _between_items(stack: list[str]) -> bool:
    """Whether cutting here keeps only whole list items: not inside an object that is itself a list item."""
    return not any(inner == "{" and outer == "[" for outer, inner in zip(stack, stack[1:]))


def repair_json(text: str) -> str:
    """The JSON value in a model's answer, made parseable where that is safe.

    Removes code fences and prose around the value, trailing commas, and escapes raw line breaks and tabs inside
    strings. An answer cut off mid-way is cut back to its last complete item and closed, so a list keeps the items
    that were finished and nothing half-written gets in. Text with no JSON in it comes back as it was.
    """
    fenced = _FENCE.search(text)
    if fenced and any(c in fenced.group(1) for c in "{["):
        text = fenced.group(1)
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return text.strip()
    out: list[str] = []
    stack: list[str] = []  # open containers: "{" or "["
    safe: tuple[int, list[str]] | None = None  # (length of out, open containers) after the last complete item
    in_string = escaped = False
    token = ""  # a number or true/false/null being read

    def end_token() -> bool:
        nonlocal token
        ok = not token or _LITERAL.fullmatch(token) is not None
        token = ""
        return ok

    for ch in text[start:]:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            elif ch in "\n\r\t":
                ch = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}[ch]
            out.append(ch)
            continue
        if ch.isalnum() or ch in "+-.":
            token += ch
            out.append(ch)
            continue
        if not end_token():
            break  # not JSON any more
        if ch == '"':
            in_string = True
            out.append(ch)
        elif ch in "{[":
            stack.append(ch)
            out.append(ch)
            if _between_items(stack):
                safe = (len(out), list(stack))
        elif ch in "}]":
            if not stack or {"}": "{", "]": "["}[ch] != stack[-1]:
                break
            while out and out[-1] in " \n\r\t":
                out.pop()
            if out and out[-1] == ",":
                out.pop()  # trailing comma
            stack.pop()
            out.append(ch)
            if not stack:
                return "".join(out)  # the whole value; anything after it is prose
            if _between_items(stack):
                safe = (len(out), list(stack))
        elif ch == ",":
            if _between_items(stack):  # everything before a comma is complete
                safe = (len(out), list(stack))
            out.append(ch)
        elif ch in ": \n\r\t":
            out.append(ch)
        else:
            break  # not JSON any more
    if safe is None:
        return text[start:].strip()
    length, still_open = safe  # cut off: back to the last complete item, then close what is open
    kept = "".join(out[:length]).rstrip().rstrip(",")
    return kept + "".join("}" if c == "{" else "]" for c in reversed(still_open))


def parse_json(text: str, schema: type[T]) -> T:
    """Validate a model's answer against ``schema``, repairing it first (see ``repair_json``)."""
    return schema.model_validate_json(repair_json(text))


@dataclass
class _Answer:
    text: str
    finish: str | None  # "stop", "length", or "loop" when the app stopped a model that was repeating itself


async def _write(client: AsyncOpenAI, settings: Settings, messages: list[dict[str, Any]], *, task: str,
                 max_tokens: int, endpoint: Endpoint, **kwargs: Any) -> _Answer:
    """One answer of the local model, read as it is written, so that a loop is stopped within seconds."""
    started = time.monotonic()
    stream = await _complete(client, settings, messages, task=task, max_tokens=max_tokens, endpoint=endpoint,
                             stream=True, stream_options={"include_usage": True}, **kwargs)
    text, finish, pieces, looked = "", None, 0, 0
    tokens: dict[str, int | None] = {}
    failure: BaseException | None = None
    try:
        async for chunk in stream:
            tokens = usage.openai_tokens(getattr(chunk, "usage", None)) or tokens
            choice = chunk.choices[0] if chunk.choices else None
            if choice is None:
                continue
            finish = getattr(choice, "finish_reason", None) or finish
            if choice.delta is None or not choice.delta.content:
                continue
            text += choice.delta.content
            pieces += 1  # llama-server sends one token at a time
            if len(text) - looked >= _LOOP_EVERY:
                looked = len(text)
                if (at := loop_cut(text)) is not None:
                    text, finish = text[:at], "loop"
                    break
    except openai.APIError as exc:
        failure = exc
        raise endpoint.error(_describe(endpoint, settings, exc)) from exc
    finally:
        if finish == "loop" and hasattr(stream, "close"):
            await stream.close()  # the server stops writing when nobody listens
        tokens = tokens or {"output_tokens": pieces}
        if (current := _session.get()) is not None:
            current.written += tokens.get("output_tokens") or pieces
        usage.record(settings.usage_log_path, provider=endpoint.provider, model=endpoint.log_model, task=task,
                     tokens=tokens, duration_s=time.monotonic() - started, error=failure)
    return _Answer(text, finish)


async def structured(
    settings: Settings,
    *,
    prompt: str,
    schema: type[T],
    system: str,
    task: str,
    image_url: str | None = None,
    client: AsyncOpenAI | None = None,
    max_tokens: int | None = None,
    endpoint: Endpoint | None = None,
) -> T:
    """Ask a model for one JSON object matching ``schema``.

    The local model gets the TSK-002.2 benchmark's best recipe: the schema in the system prompt for its descriptions,
    plus ``response_format`` so llama-server's grammar only lets valid JSON out (every list capped), at temperature 0.
    Another endpoint gets the JSON schema format and steps down to ``json_object``, then to none, when it refuses one.

    The local model may write until its context window is full, within what is left of the session (``session``), or up
    to ``max_tokens``; it is stopped as soon as it repeats itself.

    The answer is repaired (``repair_json``). If it still doesn't match: a cut-off answer is asked for again, with
    some chance in it (at temperature 0 the same answer would come back), and any other is sent back once with the
    validation error to be corrected.
    """
    endpoint = endpoint or local_endpoint(settings)
    client = client or client_for(endpoint)
    full = plain_schema(schema.model_json_schema())
    system_msg = (f"{system}\n\nReply with ONE JSON object only — no prose, no code fences — that matches this "
                  f"JSON Schema:\n{json.dumps(full, ensure_ascii=False)}")
    user: Any = prompt
    if image_url:
        user = [{"type": "image_url", "image_url": {"url": image_url}}, {"type": "text", "text": prompt}]
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_msg}, {"role": "user", "content": user}]
    if endpoint.local:
        formats: list[dict[str, Any] | None] = [
            {"type": "json_schema", "json_schema": {"name": "answer", "schema": capped_schema(full)}}]
        extra: dict[str, Any] = {"temperature": 0}
    else:
        formats = [{"type": "json_schema", "json_schema": {"name": "answer", "schema": full}},
                   {"type": "json_object"}, None]
        extra = {}

    async def answer(convo: list[dict[str, Any]]) -> _Answer:
        while True:
            fmt = formats[0]
            try:
                if endpoint.local:
                    left = (_session.get() or Session()).left
                    if not left:
                        raise endpoint.error(_session_over())
                    return await _write(client, settings, convo, task=task, endpoint=endpoint, response_format=fmt,
                                        max_tokens=min(max_tokens or left, left), **extra)
                resp = await _complete(client, settings, convo, task=task, max_tokens=max_tokens, endpoint=endpoint,
                                       **extra, **({"response_format": fmt} if fmt else {}))
                choice = resp.choices[0] if resp.choices else None
                return _Answer((choice.message.content if choice and choice.message else None) or "",
                               choice.finish_reason if choice else None)
            except ModelError as exc:
                refused = isinstance(exc.__cause__, openai.BadRequestError) and not _is_context_overflow(exc.__cause__)
                if refused and fmt is not None and len(formats) > 1:
                    formats.pop(0)  # the endpoint doesn't take this response_format: try a simpler one
                    continue
                raise

    convo = messages
    error: Exception | None = None
    for _attempt in range(2):
        got = await answer(convo)
        reply = got.text
        try:
            return parse_json(reply, schema)
        except (ValidationError, json.JSONDecodeError) as exc:
            error = exc
        if got.finish in ("length", "loop"):
            error = endpoint.error(_unfinished(endpoint, settings, got.finish, max_tokens))
            convo = messages
            if endpoint.local:
                extra = {"temperature": 0.6}
        else:
            log.info("%s: answer did not match %s, asking for a correction", endpoint.provider, schema.__name__)
            convo = messages + [
                {"role": "assistant", "content": reply or "(empty)"},
                {"role": "user", "content": f"That JSON did not match the schema: {error}. "
                                            "Reply with the corrected JSON object only."},
            ]
    if isinstance(error, ModelError):
        raise error
    raise endpoint.error(f"{endpoint.name} returned malformed JSON: {error}")


def _session_over() -> str:
    current = _session.get()
    return (f"The local model has written {current.limit if current else SESSION_TOKENS:,} tokens, the most for one "
            "session. Add the rest in a new one, or switch this job to Cloud on the Models page.")


def _unfinished(endpoint: Endpoint, settings: Settings, finish: str, max_tokens: int | None) -> str:
    """Why an answer has no end, and what the user can do about it."""
    if finish == "loop":
        return (f"{endpoint.name} got stuck repeating itself and was stopped, twice. Try a shorter note or one that "
                "names the person, or switch this job to Cloud on the Models page.")
    if not endpoint.local or max_tokens is not None:
        return f"{endpoint.name}'s answer was cut off{f' at {max_tokens} tokens' if max_tokens else ''}."
    if not (_session.get() or Session()).left:
        return _session_over()
    return (f"{endpoint.name} ran out of room: the note and the answer have to fit its {settings.local_context:,}-token "
            "context window. Pick a bigger one on the Models page, or switch this job to Cloud.")


def _text_messages(system: str, prompt: str | None, messages: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if (prompt is None) == (messages is None):
        raise ValueError("Give either prompt or messages.")
    return [{"role": "system", "content": system},
            *(messages if messages is not None else [{"role": "user", "content": prompt}])]


async def text(settings: Settings, *, prompt: str | None = None, system: str, task: str,
               messages: list[dict[str, Any]] | None = None, client: AsyncOpenAI | None = None,
               max_tokens: int | None = MAX_TOKENS, temperature: float = 0.3, endpoint: Endpoint | None = None) -> str:
    """A plain-text answer to ``prompt`` (or to a conversation in ``messages``)."""
    endpoint = endpoint or local_endpoint(settings)
    client = client or client_for(endpoint)
    resp = await _complete(client, settings, _text_messages(system, prompt, messages), task=task,
                           max_tokens=max_tokens, temperature=temperature, endpoint=endpoint)
    out = ((resp.choices[0].message.content if resp.choices else None) or "").strip()
    if not out:
        raise endpoint.error(f"{endpoint.name} returned an empty answer.")
    return out


async def stream_text(settings: Settings, *, prompt: str | None = None, system: str, task: str,
                      messages: list[dict[str, Any]] | None = None, client: AsyncOpenAI | None = None,
                      max_tokens: int | None = MAX_TOKENS, temperature: float = 0.3,
                      endpoint: Endpoint | None = None,
                      on_usage: Callable[[dict[str, int | None]], Any] | None = None) -> AsyncIterator[str]:
    """Like ``text``, but yields the answer piece by piece as the model writes it.

    The call is logged once the stream ends, stops with an error, or the caller stops reading; ``on_usage`` then gets
    its token counts (``usage.openai_tokens``; empty when the model didn't get to say).
    """
    endpoint = endpoint or local_endpoint(settings)
    client = client or client_for(endpoint)
    started = time.monotonic()
    stream = await _complete(client, settings, _text_messages(system, prompt, messages), task=task,
                             max_tokens=max_tokens, temperature=temperature, endpoint=endpoint, stream=True,
                             stream_options={"include_usage": True})
    last: Any = None
    failure: BaseException | None = None
    try:
        async for chunk in stream:
            last = chunk
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta is not None and delta.content:
                yield delta.content
    except openai.APIError as exc:
        failure = exc
        raise endpoint.error(_describe(endpoint, settings, exc)) from exc
    finally:
        _log(settings, task, started, last, error=failure, endpoint=endpoint)
        if on_usage is not None:
            on_usage(usage.openai_tokens(getattr(last, "usage", None)))


# ------------------------------------------------------------------ streaming tool chat (advisor, review)


def openai_tools(declarations: list[Any]) -> list[dict[str, Any]]:
    """Gemini FunctionDeclarations as OpenAI tools."""
    return [{"type": "function", "function": {
        "name": d.name,
        "description": d.description or "",
        "parameters": d.parameters_json_schema or {"type": "object", "properties": {}},
    }} for d in declarations]


SyncExecutor = Callable[[str, dict[str, Any]], tuple[dict[str, Any], list[dict[str, Any]]]]


def _web_label(name: str, args: dict[str, Any]) -> str:
    if name == "web_search":
        return f"Searching the web for “{args.get('query', '')}”"
    return f"Reading {args.get('url', 'a web page')}"


async def tool_chat(
    settings: Settings,
    *,
    task: str,
    system: str,
    declarations: list[Any],
    messages: list[dict[str, str]],
    execute: SyncExecutor,
    label: Callable[[str, dict[str, Any]], str],
    max_rounds: int = MAX_TOOL_ROUNDS,
    web: WebTools | None = None,
    client: AsyncOpenAI | None = None,
    prefetch: list[tuple[str, dict[str, Any]]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Stream a local-model chat that may call the app's tools (and web tools while online).

    ``prefetch``: app tool calls to run first and hand over as lookups already done, because small models rarely
    start a tool call on their own. Yields the events of ``advisor.tool_chat``: text, tool, the tools' own extra
    events, then done or error.
    """
    client = client or make_client(settings)
    history = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": m["content"].strip()}
               for m in messages[-MAX_HISTORY:] if (m.get("content") or "").strip()]
    if not history or history[-1]["role"] != "user":
        yield {"type": "error", "message": "The last message must come from the user."}
        return
    tools = openai_tools(declarations)
    web_names: set[str] = set()
    if web is not None:
        extra = await web.tools()
        web_names = {t["function"]["name"] for t in extra}
        tools += extra
        if extra:
            system += "\n\n" + WEB_SYSTEM_NOTE
    convo: list[dict[str, Any]] = [{"role": "system", "content": system}, *history]
    if prefetch:
        done: list[dict[str, Any]] = []
        for i, (name, args) in enumerate(prefetch):
            yield {"type": "tool", "name": name, "label": label(name, args)}
            answer, events = await asyncio.to_thread(execute, name, args)
            for event in events:
                yield event
            done.append({"id": f"prefetch-{i}", "name": name, "args": args,
                         "result": json.dumps(answer, ensure_ascii=False, default=str)})
        convo.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": d["id"], "type": "function",
             "function": {"name": d["name"], "arguments": json.dumps(d["args"], ensure_ascii=False)}} for d in done]})
        convo += [{"role": "tool", "tool_call_id": d["id"], "content": d["result"]} for d in done]

    for round_no in range(max_rounds + 1):
        offer = tools if round_no < max_rounds else None  # last round: answer, no tools
        started = time.monotonic()
        stream = await _complete(client, settings, convo, task=task, temperature=0.3, stream=True,
                                 stream_options={"include_usage": True}, **({"tools": offer} if offer else {}))
        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        last = None
        try:
            async for chunk in stream:
                last = chunk
                delta = chunk.choices[0].delta if chunk.choices else None
                if delta is None:
                    continue
                if delta.content:
                    content.append(delta.content)
                    yield {"type": "text", "delta": delta.content}
                for tc in delta.tool_calls or []:
                    slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    slot["id"] = tc.id or slot["id"]
                    if tc.function is not None:
                        slot["name"] += tc.function.name or ""
                        slot["arguments"] += tc.function.arguments or ""
        except openai.APIError as exc:
            _log(settings, task, started, error=exc)
            raise LocalLLMError(f"Local model error: {exc}") from exc
        _log(settings, task, started, last)
        if not calls or not offer:
            break
        ordered = [calls[i] for i in sorted(calls)]
        for i, c in enumerate(ordered):
            c["id"] = c["id"] or f"call-{round_no}-{i}"
        convo.append({"role": "assistant", "content": "".join(content), "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
            for c in ordered]})
        for c in ordered:
            try:
                args = json.loads(c["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError
            except ValueError:
                args = None
            if args is None:
                result = json.dumps({"error": "The tool arguments were not a JSON object."})
            elif c["name"] in web_names and web is not None:
                yield {"type": "tool", "name": c["name"], "label": _web_label(c["name"], args)}
                result = await web.execute(c["name"], args)
            else:
                yield {"type": "tool", "name": c["name"], "label": label(c["name"], args)}
                answer, events = await asyncio.to_thread(execute, c["name"], args)
                for event in events:
                    yield event
                result = json.dumps(answer, ensure_ascii=False, default=str)
            convo.append({"role": "tool", "tool_call_id": c["id"], "content": result})
    yield {"type": "done"}


# ------------------------------------------------------------------ one question (CLI), with web tools


async def chat(
    settings: Settings,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    execute: Executor | None = None,
    client: AsyncOpenAI | None = None,
    max_rounds: int = MAX_TOOL_ROUNDS,
    temperature: float = 0.3,
) -> ChatResult:
    """Chat with the local model, running its tool calls through ``execute`` until it answers."""
    client = client or make_client(settings)
    messages = list(messages)
    steps: list[ToolStep] = []
    seen: dict[str, str] = {}
    for round_no in range(max_rounds + 1):
        offer = tools if tools and execute and round_no < max_rounds else None  # last round: answer, no tools
        resp = await _complete(client, settings, messages, temperature=temperature,
                               **({"tools": offer} if offer else {}))
        msg = resp.choices[0].message
        calls = msg.tool_calls or []
        if not calls or not offer:
            return ChatResult((msg.content or "").strip(), steps)
        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.function.name, "arguments": c.function.arguments}} for c in calls],
        })
        for c in calls:
            try:
                args = json.loads(c.function.arguments or "{}")
                if not isinstance(args, dict):
                    raise ValueError
            except ValueError:
                args, result = {}, json.dumps({"error": "The tool arguments were not a JSON object."})
            else:
                key = f"{c.function.name}:{json.dumps(args, sort_keys=True)}"
                if key in seen:  # small models repeat themselves; don't hit the network twice
                    result = seen[key]
                else:
                    result = seen[key] = await execute(c.function.name, args)
            steps.append(ToolStep(c.function.name, args, result))
            messages.append({"role": "tool", "tool_call_id": c.id, "content": result})
    return ChatResult("", steps)  # not reached: the last round offers no tools


async def ask(
    settings: Settings,
    question: str,
    *,
    system: str | None = None,
    web: WebTools | None = None,
    client: AsyncOpenAI | None = None,
) -> ChatResult:
    """One question to the local model, with internet tools while online (unless SHOGAI_LOCAL_WEB=off)."""
    web = web if web is not None else web_tools_for(settings)
    tools = await web.tools() if web else []
    prompt = f"{system or DEFAULT_SYSTEM}\nToday's date: {date.today().isoformat()}."
    if tools:
        prompt += "\n" + WEB_SYSTEM_NOTE
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": question}]
    # Small local models often answer from memory instead of opening a link the user gave, so read those
    # links first and hand them over as lookups already done.
    prefetched: list[ToolStep] = []
    if any(t["function"]["name"] == "open_url" for t in tools):
        for i, url in enumerate(question_links(question)[:MAX_PREFETCH]):
            result = await web.execute("open_url", {"url": url})
            call_id = f"prefetch-{i}"
            messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": call_id, "type": "function",
                 "function": {"name": "open_url", "arguments": json.dumps({"url": url})}}]})
            messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
            prefetched.append(ToolStep("open_url", {"url": url}, result))
    out = await chat(settings, messages, tools=tools, execute=web.execute if tools else None, client=client)
    out.steps[:0] = prefetched
    return out


def question_links(text: str) -> list[str]:
    """http(s) links in a question, without trailing punctuation, first occurrence order."""
    links = [m.group(0).rstrip(".,;:!?") for m in _LINK.finditer(text)]
    return list(dict.fromkeys(links))


async def read_url(settings: Settings, url: str) -> str:
    """A web page as text for the local model (it has no URL tool of its own like Gemini's url_context)."""
    web = web_tools_for(settings)
    if web is None:
        if settings.offline:
            raise LocalLLMError("Offline mode is on (SHOGAI_OFFLINE=1), so links can't be opened.")
        raise LocalLLMError("Internet access is off for the local model (SHOGAI_LOCAL_WEB=off), so it can't read links.")
    if not await web.online():
        raise LocalLLMError("This machine is offline, so the local model can't read the link.")
    result = json.loads(await web.execute("open_url", {"url": url}))
    if "error" in result:
        raise LocalLLMError(f"Couldn't read {url}: {result['error']}")
    title = result.get("title") or ""
    return (f"Page: {result.get('url') or url}\n" + (f"Title: {title}\n" if title else "") + "\n"
            + (result.get("text") or ""))


def _main() -> None:
    ap = argparse.ArgumentParser(description="Ask the local model a question (internet tools while online).")
    ap.add_argument("question")
    args = ap.parse_args()
    settings = load_settings()

    async def run() -> ChatResult:
        web = web_tools_for(settings)
        online = await web.online() if web else False
        state = "off (offline, SHOGAI_OFFLINE=1 or SHOGAI_LOCAL_WEB=off)"
        if online:
            state = f"on, {web.search.provider} search" if web.search.provider else "on, open_url only (no search provider)"
        print(f"[internet tools: {state}]", file=sys.stderr)
        return await ask(settings, args.question, web=web)

    try:
        result = asyncio.run(run())
    except LocalLLMError as exc:
        sys.exit(str(exc))
    for s in result.steps:
        print(f"[{s.name} {json.dumps(s.arguments, ensure_ascii=False)} → {s.result[:120]}…]", file=sys.stderr)
    print(result.text)


if __name__ == "__main__":
    _main()
