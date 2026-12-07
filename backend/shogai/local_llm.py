"""Client for the local model (llama-server from ./scripts/local-llm.sh, OpenAI-compatible API).

For now: chat with tool calling, and ``ask``, which gives the model internet tools while this machine is
online (see web_tools.py). TSK-002.3 adds structured JSON and streaming.

Try it:  cd backend && uv run python -m shogai.local_llm "What is the weather like in Da Nang in March?"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable

import openai
from openai import AsyncOpenAI

from .config import Settings, load_settings
from .web_tools import WEB_SYSTEM_NOTE, SearchConfig, WebTools

MAX_TOOL_ROUNDS = 4  # small model: a few lookups, then it must answer
MAX_TOKENS = 1024
SHRUNK_TOOL_CHARS = 1500  # tool results are cut to this when the prompt outgrows the context window

DEFAULT_SYSTEM = "You are a helpful assistant. Reply in the language the user writes in. Be concise."

Executor = Callable[[str, dict[str, Any]], Awaitable[str]]


class LocalLLMError(Exception):
    pass


@dataclass
class ToolStep:
    name: str
    arguments: dict[str, Any]
    result: str


@dataclass
class ChatResult:
    text: str
    steps: list[ToolStep] = field(default_factory=list)


def make_client(settings: Settings) -> AsyncOpenAI:
    # llama-server needs no key; the client library wants one anyway.
    return AsyncOpenAI(base_url=settings.local_llm_url, api_key="local", timeout=5 * 60, max_retries=0)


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


async def _complete(client: AsyncOpenAI, settings: Settings, messages: list[dict[str, Any]], **kwargs):
    for attempt in range(2):
        try:
            return await client.chat.completions.create(model="local", messages=messages, max_tokens=MAX_TOKENS,
                                                        **kwargs)
        except openai.APIConnectionError as exc:
            raise LocalLLMError(f"The local model is not reachable at {settings.local_llm_url}. "
                                "Start it with ./scripts/local-llm.sh") from exc
        except openai.BadRequestError as exc:
            if "exceed_context_size" in str(exc) and attempt == 0 and _shrink_tool_results(messages):
                continue
            raise LocalLLMError(f"The local model refused the request: {exc}") from exc
        except openai.APIError as exc:
            raise LocalLLMError(f"Local model error: {exc}") from exc
    raise AssertionError("unreachable")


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
    return await chat(settings, messages, tools=tools, execute=web.execute if tools else None, client=client)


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
