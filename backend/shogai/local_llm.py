"""Client for the local model (llama-server from ./scripts/local-llm.sh, OpenAI-compatible API).

The backend uses it for the jobs set to the local provider (SHOGAI_PROVIDER=local or SHOGAI_PROVIDER_<JOB>=local):

- ``structured``  JSON that matches a pydantic schema (note and photo analysis, profile merging, library scan)
- ``text``        plain text (reply drafts)
- ``tool_chat``   a streaming chat that calls the app's tools (advisor, review), with the same events as
                  ``advisor.tool_chat`` for Gemini
- ``ask``         one question with internet tools while this machine is online (see web_tools.py)

Try it:  cd backend && uv run python -m shogai.local_llm "What is the weather like in Da Nang in March?"
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, AsyncIterator, Awaitable, Callable, TypeVar

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from . import usage
from .config import Settings, load_settings
from .gemini import GeminiError, _strip_fences
from .web_tools import WEB_SYSTEM_NOTE, SearchConfig, WebTools

T = TypeVar("T", bound=BaseModel)

MAX_TOOL_ROUNDS = 4  # small model: a few lookups, then it must answer
MAX_TOKENS = 1024
STRUCTURED_MAX_TOKENS = 3000  # a full note analysis; a loop stops here instead of running on
MAX_LIST_ITEMS = 20  # every JSON list is capped: small models otherwise repeat items until the token limit
SHRUNK_TOOL_CHARS = 1500  # tool results are cut to this when the prompt outgrows the context window
MAX_PREFETCH = 2  # links in the question that are read before the model answers
MAX_HISTORY = 20  # chat turns sent to the local model (its context is small)
_LINK = re.compile(r"https?://[^\s<>\"'`)\]]+")

DEFAULT_SYSTEM = "You are a helpful assistant. Reply in the language the user writes in. Be concise."

Executor = Callable[[str, dict[str, Any]], Awaitable[str]]


class LocalLLMError(GeminiError):
    """A user-presentable failure of the local model (shown like a Gemini error)."""


@dataclass
class ToolStep:
    name: str
    arguments: dict[str, Any]
    result: str


@dataclass
class ChatResult:
    text: str
    steps: list[ToolStep] = field(default_factory=list)


_clients: dict[tuple[str, int], AsyncOpenAI] = {}


def make_client(settings: Settings) -> AsyncOpenAI:
    """One client per URL and event loop: its connection pool belongs to the loop that opened it."""
    try:
        loop = id(asyncio.get_running_loop())
    except RuntimeError:
        loop = 0
    key = (settings.local_llm_url, loop)
    if key not in _clients:
        # llama-server needs no key; the client library wants one anyway.
        _clients[key] = AsyncOpenAI(base_url=settings.local_llm_url, api_key="local", timeout=5 * 60, max_retries=0)
    return _clients[key]


def web_tools_for(settings: Settings) -> WebTools | None:
    if settings.local_web == "off":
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


def _log(settings: Settings, task: str, started: float, resp: Any = None, error: BaseException | None = None) -> None:
    usage.record(settings.usage_log_path, provider="local", model=settings.local_model, task=task,
                 tokens=usage.openai_tokens(getattr(resp, "usage", None)), duration_s=time.monotonic() - started,
                 error=error)


async def _complete(client: AsyncOpenAI, settings: Settings, messages: list[dict[str, Any]], *, task: str = "chat",
                    max_tokens: int = MAX_TOKENS, **kwargs):
    """One completion (or the start of a stream). Too long for the context: cut tool results once and retry."""
    for attempt in range(2):
        started = time.monotonic()
        try:
            resp = await client.chat.completions.create(model="local", messages=messages, max_tokens=max_tokens,
                                                        **kwargs)
        except openai.APIConnectionError as exc:
            _log(settings, task, started, error=exc)
            raise LocalLLMError(f"The local model is not reachable at {settings.local_llm_url}. "
                                "Start it with ./scripts/local-llm.sh") from exc
        except openai.BadRequestError as exc:
            _log(settings, task, started, error=exc)
            if _is_context_overflow(exc):
                if attempt == 0 and _shrink_tool_results(messages):
                    continue
                raise LocalLLMError(_too_long(settings)) from exc
            if "image input is not supported" in str(exc).lower() or "mmproj" in str(exc).lower():
                raise LocalLLMError("The local model was started without vision. Restart ./scripts/local-llm.sh "
                                    "with SHOGAI_LOCAL_LLM_VISION=on (the default).") from exc
            raise LocalLLMError(f"The local model refused the request: {exc}") from exc
        except openai.APIError as exc:
            _log(settings, task, started, error=exc)
            raise LocalLLMError(f"Local model error: {exc}") from exc
        if not kwargs.get("stream"):
            _log(settings, task, started, resp)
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


async def structured(
    settings: Settings,
    *,
    prompt: str,
    schema: type[T],
    system: str,
    task: str,
    image_url: str | None = None,
    client: AsyncOpenAI | None = None,
    max_tokens: int = STRUCTURED_MAX_TOKENS,
) -> T:
    """Ask the local model for one JSON object matching ``schema`` (grammar-constrained, lists capped).

    Same recipe as the TSK-002.2 benchmark's best run: the schema in the system prompt for its descriptions,
    plus ``response_format`` so llama-server's grammar only lets valid JSON out, at temperature 0.
    """
    client = client or make_client(settings)
    full = plain_schema(schema.model_json_schema())
    system_msg = (f"{system}\n\nReply with ONE JSON object only — no prose, no code fences — that matches this "
                  f"JSON Schema:\n{json.dumps(full, ensure_ascii=False)}")
    user: Any = prompt
    if image_url:
        user = [{"type": "image_url", "image_url": {"url": image_url}}, {"type": "text", "text": prompt}]
    messages = [{"role": "system", "content": system_msg}, {"role": "user", "content": user}]
    fmt = {"type": "json_schema", "json_schema": {"name": "answer", "schema": capped_schema(full)}}
    error: Exception | None = None
    for _attempt in range(2):  # a cut-off answer is retried once
        resp = await _complete(client, settings, messages, task=task, max_tokens=max_tokens, temperature=0,
                               response_format=fmt)
        choice = resp.choices[0]
        text = choice.message.content or ""
        try:
            return schema.model_validate_json(_strip_fences(text))
        except (ValidationError, json.JSONDecodeError) as exc:
            error = exc
            if choice.finish_reason == "length":
                error = LocalLLMError(f"The local model's answer was cut off at {max_tokens} tokens.")
    raise LocalLLMError(f"The local model returned malformed JSON: {error}")


async def text(settings: Settings, *, prompt: str, system: str, task: str, client: AsyncOpenAI | None = None,
               max_tokens: int = MAX_TOKENS) -> str:
    client = client or make_client(settings)
    resp = await _complete(client, settings, [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                           task=task, max_tokens=max_tokens, temperature=0.3)
    out = (resp.choices[0].message.content or "").strip()
    if not out:
        raise LocalLLMError("The local model returned an empty answer.")
    return out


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
) -> AsyncIterator[dict[str, Any]]:
    """Stream a local-model chat that may call the app's tools (and web tools while online).

    Yields the events of ``advisor.tool_chat``: text, tool, the tools' own extra events, then done or error.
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
        state = "off (offline or SHOGAI_LOCAL_WEB=off)"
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
