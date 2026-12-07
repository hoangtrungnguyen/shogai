"""Feature 2 — Advisor: a streaming Gemini chat agent grounded in the people database.

The agent sees an index of everyone, the full profiles of the people the user is
focused on, and can call tools to read any other profile, search all notes, or
open the detailed analysis behind a citation like [s3]."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any, AsyncIterator, Callable

from google.genai import types

from . import local_llm
from .config import Settings
from .gemini import GeminiService
from .prompts import ADVISOR_SYSTEM
from .properties import DEFAULT_PRIORITY
from .store import Person, Store, StoreError, split_references, strip_source_log

MAX_TOOL_ROUNDS = 6
MAX_HISTORY = 40
MAX_FOCUS = 5
# The local model's context is small (8k tokens): its system prompt may take this share of it, the rest is for the
# chat, tool results and the answer. Characters per token measured on real notes (Vietnamese names: ~2.9).
LOCAL_PROMPT_SHARE = 0.55
CHARS_PER_TOKEN = 2.8

TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="list_people",
        description="List everyone in the knowledge base with id, relationship, tags and one-line summary.",
    ),
    types.FunctionDeclaration(
        name="get_person_profile",
        description="Read the full Markdown profile of one person (includes their Source Log).",
        parameters_json_schema={
            "type": "object",
            "properties": {"person": {"type": "string", "description": "Person id (e.g. 'jane-doe') or name."}},
            "required": ["person"],
        },
    ),
    types.FunctionDeclaration(
        name="search_notes",
        description=(
            "Keyword search across every profile and source analysis. Use it for questions spanning several "
            "people or for specific details (e.g. 'birthday', 'allergic', 'hiking')."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A few keywords."}},
            "required": ["query"],
        },
    ),
    types.FunctionDeclaration(
        name="get_source",
        description=(
            "Open the detailed analysis behind a citation such as [s3]: observations with evidence, quotes, "
            "visible text, fact-check verdicts and web sources."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "person": {"type": "string", "description": "Person id or name."},
                "source_id": {"type": "string", "description": "Source id such as 's3'."},
            },
            "required": ["person", "source_id"],
        },
    ),
]


MAX_DONE_SHOWN = 5


def follow_ups_block(person: Person) -> str:
    """The person's follow-ups (follow-ups.md) as text to append to their profile: open ones, a few done."""
    open_items = [f for f in person.follow_ups if f.open]
    done = [f for f in person.follow_ups if f.done][:MAX_DONE_SHOWN]
    if not open_items and not done:
        return ""
    lines = ["", "", "## Follow-ups (the user's own list: check-ins they scheduled, promises to keep)"]
    lines += [f"- [ ] {f.describe()}" for f in open_items]
    lines += [f"- [x] {f.describe()}" for f in done]
    return "\n".join(lines)


INTENTION_HINT_CHARS = 100


def intention_block(person: Person) -> str:
    """The user's intention for the relationship (intention.md), to append to their profile."""
    if not person.intention:
        return ""
    return "\n\n## My intention (the user's own words: what they want for this relationship)\n" + person.intention


def intention_hint(person: Person) -> str:
    """Its first line, shortened, for the people index."""
    first = next((line.strip(" #-*>\t") for line in person.intention.splitlines() if line.strip(" #-*>\t")), "")
    return first if len(first) <= INTENTION_HINT_CHARS else first[: INTENTION_HINT_CHARS - 1].rstrip() + "…"


def local_profile(raw: str, cap: int) -> str:
    """A profile for the local model's small context: without the Source Log (only the list of sources), and cut
    to ``cap`` characters if still too long."""
    rest, references = split_references(raw)
    text = strip_source_log(rest) + (f"\n\n## References\n{references.strip()}" if references else "")
    if len(text) > cap:
        text = text[:cap].rstrip() + "\n…(the rest of this profile was cut to fit the local model)"
    return text


class Advisor:
    def __init__(self, store: Store, gem: GeminiService, settings: Settings):
        self.store = store
        self.gem = gem
        self.settings = settings

    # ------------------------------------------------------------------ prompt
    def people_index(self, budget_chars: int | None = None) -> tuple[int, str]:
        """Everyone, one line each. With a budget (the local model): shorter lines, highest priority first, cut off
        when the budget runs out, with a pointer to the tools for the rest."""
        people = self.store.list_people()
        if budget_chars is not None:
            return len(people), self._compact_index(people, budget_chars)
        lines = []
        for p in people:
            line = f"- {p.name} (id: {p.slug})"
            if p.relationship:
                line += f" — {p.relationship}"
            if p.summary:
                line += f" — {p.summary}"
            if p.aliases:
                line += f" (aka {', '.join(p.aliases)})"
            if p.properties["priority"] != DEFAULT_PRIORITY:  # the prompt explains a missing tag
                line += f" [priority {p.properties['priority']}]"
            if p.properties.get("follow_up"):
                line += " [follow up]"
            if p.intention:
                line += f" [intention: {intention_hint(p)}]"
            open_items = [f for f in p.follow_ups if f.open]
            if open_items:
                more = f"; {len(open_items) - 1} more" if len(open_items) > 1 else ""
                line += f" [next: {open_items[0].describe()}{more}]"
            lines.append(line)
        return len(people), "\n".join(lines) or "(empty — suggest adding someone on the Consume page)"

    @staticmethod
    def _compact_index(people: list[Person], budget_chars: int) -> str:
        if not people:
            return "(empty — suggest adding someone on the Consume page)"
        # Highest priority first; then people to follow up with; names stay alphabetical within a group.
        ranked = sorted(people, key=lambda p: (p.properties["priority"], not p.properties.get("follow_up")))
        lines: list[str] = []
        used = 120  # room for the closing "…and N more" line
        for p in ranked:
            line = f"- {p.name} (id: {p.slug})"
            if p.relationship:
                line += f" — {p.relationship}"
            if p.aliases:
                line += f" (aka {', '.join(p.aliases)})"
            if p.properties["priority"] != DEFAULT_PRIORITY:
                line += f" [priority {p.properties['priority']}]"
            if p.properties.get("follow_up"):
                line += " [follow up]"
            if used + len(line) + 1 > budget_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if len(lines) < len(people):
            lines.append(f"- …and {len(people) - len(lines)} more, left out to fit the context: find them with "
                         "list_people or search_notes.")
        return "\n".join(lines)

    def system_prompt(self, focus: list[str], local: bool = False) -> str:
        """The advisor's instructions, the people index and the focused profiles. ``local``: sized for the local
        model's context (short index lines, focused profiles first, the index fills what is left)."""
        today = date.today().isoformat()
        budget_total = int(self.settings.local_context * LOCAL_PROMPT_SHARE * CHARS_PER_TOKEN) if local else 0
        refs = [r for r in dict.fromkeys(focus[:MAX_FOCUS]) if self.store.resolve(r)]
        # Focused profiles may take most of the local budget, shared equally; the index gets the rest.
        cap = max(2_000, int(budget_total * 0.8) // max(1, len(refs))) if local else 0
        blocks = []
        seen: set[str] = set()
        for ref in focus[:MAX_FOCUS]:
            slug = self.store.resolve(ref)
            if not slug or slug in seen:
                continue
            seen.add(slug)
            person = self.store.get(slug)
            profile = person.raw.strip()
            if local:
                profile = local_profile(profile, cap)
            blocks.append(
                f"\n=== PROFILE: {person.name} (id: {slug}) ===\n{profile}{intention_block(person)}{follow_ups_block(person)}\n"
                f"=== END PROFILE: {person.name} ==="
            )
        focus_text = ""
        if blocks:
            focus_text = "\nThe user is currently focused on the following people; their full profiles are included:\n" + "\n".join(blocks)
        budget = None
        if local:
            frame = ADVISOR_SYSTEM.format(today=today, count=0, index="", focus=focus_text,
                                          default_priority=DEFAULT_PRIORITY)
            budget = max(0, budget_total - len(frame))
        count, index = self.people_index(budget)
        return ADVISOR_SYSTEM.format(today=today, count=count, index=index, focus=focus_text,
                                     default_priority=DEFAULT_PRIORITY)

    # ------------------------------------------------------------------- tools
    def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "list_people":
                return {"people": [p.to_summary() for p in self.store.list_people()]}
            if name == "get_person_profile":
                ref = str(args.get("person", ""))
                slug = self.store.resolve(ref)
                if not slug:
                    names = ", ".join(p.name for p in self.store.list_people()) or "nobody yet"
                    return {"error": f"No person matching {ref!r}. People in the knowledge base: {names}."}
                person = self.store.get(slug)
                return {"id": slug, "profile": person.raw + intention_block(person) + follow_ups_block(person)}
            if name == "search_notes":
                results = self.store.search(str(args.get("query", "")), limit=12)
                return {"results": results} if results else {"results": [], "note": "No matches."}
            if name == "get_source":
                ref = str(args.get("person", ""))
                slug = self.store.resolve(ref)
                if not slug:
                    return {"error": f"No person matching {ref!r}."}
                record, text = self.store.get_source(slug, str(args.get("source_id", "")))
                return {"person": slug, "source_id": record.id, "markdown": text}
            return {"error": f"Unknown tool {name!r}."}
        except StoreError as exc:
            return {"error": str(exc)}

    def tool_label(self, name: str, args: dict[str, Any]) -> str:
        if name == "list_people":
            return "Looking through everyone"
        if name == "get_person_profile":
            slug = self.store.resolve(str(args.get("person", "")))
            who = self.store.get(slug).name if slug else args.get("person", "?")
            return f"Reading {who}'s profile"
        if name == "search_notes":
            return f"Searching notes for “{args.get('query', '')}”"
        if name == "get_source":
            slug = self.store.resolve(str(args.get("person", "")))
            who = self.store.get(slug).name if slug else args.get("person", "?")
            return f"Opening source {args.get('source_id', '?')} of {who}"
        return f"Using {name}"

    # -------------------------------------------------------------------- chat
    async def chat(self, messages: list[dict[str, str]], focus: list[str]) -> AsyncIterator[dict[str, Any]]:
        if self.settings.uses_local("advisor"):
            # The local model also gets internet tools while online (unless SHOGAI_LOCAL_WEB=off).
            async for event in local_llm.tool_chat(
                self.settings,
                task="advisor",
                system=self.system_prompt(focus, local=True),
                declarations=TOOL_DECLARATIONS,
                messages=messages,
                execute=lambda name, args: (self.execute_tool(name, args), []),
                label=self.tool_label,
                web=local_llm.web_tools_for(self.settings),
            ):
                yield event
            return
        async for event in tool_chat(
            self.gem,
            model=self.settings.model_advisor,
            thinking=self.settings.advisor_thinking,
            task="advisor",
            system=self.system_prompt(focus),
            declarations=TOOL_DECLARATIONS,
            messages=messages,
            execute=lambda name, args: (self.execute_tool(name, args), []),
            label=self.tool_label,
        ):
            yield event


# A tool runs in a worker thread and returns (response for the model, extra events for the UI).
ToolExecutor = Callable[[str, dict[str, Any]], tuple[dict[str, Any], list[dict[str, Any]]]]


async def tool_chat(
    gem: GeminiService,
    *,
    model: str,
    thinking: str | None,
    task: str,
    system: str,
    declarations: list[types.FunctionDeclaration],
    messages: list[dict[str, str]],
    execute: ToolExecutor,
    label: Callable[[str, dict[str, Any]], str],
    max_rounds: int = MAX_TOOL_ROUNDS,
) -> AsyncIterator[dict[str, Any]]:
    """Stream a Gemini chat that may call tools: yields text, tool, (extra) and done/error events."""
    contents: list[types.Content] = []
    for msg in messages[-MAX_HISTORY:]:
        text = (msg.get("content") or "").strip()
        if not text:
            continue
        role = "model" if msg.get("role") == "assistant" else "user"
        contents.append(types.Content(role=role, parts=[types.Part(text=text)]))
    if not contents or contents[-1].role != "user":
        yield {"type": "error", "message": "The last message must come from the user."}
        return

    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=declarations)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    # The last round has tools switched off, so a long run of lookups still ends with an answer.
    last_config = config.model_copy(update={"tool_config": types.ToolConfig(
        function_calling_config=types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.NONE))})
    for _round in range(max_rounds + 1):
        stream = await gem.stream(model=model, contents=contents, config=last_config if _round == max_rounds else config,
                                  thinking=thinking, task=task)
        parts: list[types.Part] = []
        calls: list[types.FunctionCall] = []
        async for chunk in stream:
            candidate = (chunk.candidates or [None])[0]
            if candidate is None or candidate.content is None or not candidate.content.parts:
                continue
            for part in candidate.content.parts:
                parts.append(part)  # keep as-is: thought signatures must round-trip
                if part.function_call:
                    calls.append(part.function_call)
                elif part.text and not part.thought:
                    yield {"type": "text", "delta": part.text}
        if not calls:
            break
        if _round == max_rounds:
            yield {"type": "text", "delta": "\n\n_(Stopped: too many lookups in one answer.)_"}
            break
        contents.append(types.Content(role="model", parts=parts))
        responses = []
        for call in calls:
            args = dict(call.args or {})
            yield {"type": "tool", "name": call.name, "label": label(call.name or "", args)}
            result, events = await asyncio.to_thread(execute, call.name or "", args)
            for event in events:
                yield event
            responses.append(
                types.Part(function_response=types.FunctionResponse(id=call.id, name=call.name, response=result))
            )
        contents.append(types.Content(role="user", parts=responses))
    yield {"type": "done"}
