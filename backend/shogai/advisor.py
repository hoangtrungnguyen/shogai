"""Feature 2 — Advisor: a streaming Gemini chat agent grounded in the people database.

The agent sees an index of everyone, the full profiles of the people the user is
focused on, and can call tools to read any other profile, search all notes, or
open the detailed analysis behind a citation like [s3]."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import date
from typing import Any, AsyncIterator, Callable

from google.genai import types
from pydantic import BaseModel, Field

from . import local_llm
from .config import Settings
from .gemini import GeminiService
from .prompts import ADVISOR_SYSTEM, LOOKUP_SYSTEM
from .properties import DEFAULT_PRIORITY
from .store import Person, Store, StoreError, fold, split_references, strip_source_log

MAX_TOOL_ROUNDS = 6
MAX_HISTORY = 40
MAX_FOCUS = 5
# The local model's context is small (8k tokens): its system prompt may take this share of it, the rest is for the
# chat, tool results and the answer. Characters per token measured on real notes (Vietnamese names: ~2.9).
LOCAL_PROMPT_SHARE = 0.55
CHARS_PER_TOKEN = 2.8
# Small local models rarely call tools on their own (TSK-002.6: 0 of 6 questions), so the app looks up the people a
# question names and runs the searches the model plans, and hands the results over as lookups already done. The
# system prompt then gets a smaller share, and the looked-up profiles and search hits get these.
LOCAL_PROMPT_SHARE_PREFETCH = 0.40
LOCAL_PROFILES_SHARE = 0.20
LOCAL_HITS_SHARE = 0.15
MAX_PREFETCH_PEOPLE = 3
MAX_PREFETCH_SEARCHES = 3
LOCAL_SNIPPET_CHARS = 250
MIN_HITS_PER_SEARCH = 3
MIN_NAME_CHARS = 4  # shorter one-word names are too easily ordinary words
# A question about a note ("quote the latest note about Abigail") opens one: the cited source, else the newest.
LOCAL_SOURCE_SHARE = 0.12
MAX_PREFETCH_SOURCES = 2
_CITED = re.compile(r"(?<![\w\[])\[?s(\d{1,4})\]?(?!\w)", re.I)
# The warning analyzers/base.py writes into a source the model judged not to be about the person.
UNRELATED_MARK = "does not appear to concern"
_ASKS_FOR_NOTE = re.compile(r"(?<!\w)(notes?|sources?|quote[sd]?|quoting|memos?|ghi chu|nguon|trich)(?!\w)")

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


class LookupTopic(BaseModel):
    words: str = Field(description="A word or short phrase copied from the message.")
    translated: str = Field(description="The same in the notes' language (the same words if already in it).")


class LookupPlan(BaseModel):
    """What the local advisor searches for in one message (LOOKUP_SYSTEM)."""

    topics: list[LookupTopic] = Field(default_factory=list, max_length=2,
                                      description="0 to 2 topics to search for; empty for greetings and thanks.")


# Words the planner copies from small talk; never worth a search.
_NO_SEARCH = {"hi", "hello", "hey", "thanks", "thank", "thank you", "ok", "okay", "chao", "xin chao", "cam on"}
_WORD = re.compile(r"[^\W_]+")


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

    def local_chars(self, share: float) -> int:
        """That share of the local model's context, in characters."""
        return int(self.settings.local_context * share * CHARS_PER_TOKEN)

    def system_prompt(self, focus: list[str], local: bool = False, share: float = LOCAL_PROMPT_SHARE) -> str:
        """The advisor's instructions, the people index and the focused profiles. ``local``: sized for the local
        model's context (``share`` of it: short index lines, focused profiles first, the index fills what is left)."""
        today = date.today().isoformat()
        budget_total = self.local_chars(share) if local else 0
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
    def execute_tool(self, name: str, args: dict[str, Any], *, profile_cap: int | None = None,
                     hits: int = 12, snippet_cap: int | None = None, source_cap: int | None = None) -> dict[str, Any]:
        """Run one advisor tool. The caps keep results small for the local model: profiles without the Source Log
        and cut to ``profile_cap`` characters, at most ``hits`` search hits of ``snippet_cap`` characters, sources cut
        to ``source_cap``."""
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
                profile = person.raw if profile_cap is None else local_profile(person.raw.strip(), profile_cap)
                return {"id": slug, "profile": profile + intention_block(person) + follow_ups_block(person)}
            if name == "search_notes":
                among = {s for s in (self.store.resolve(str(r)) for r in args.get("people") or []) if s}
                results = self.store.search(str(args.get("query", "")), limit=hits * 10 if among else hits)
                if among:
                    results = [r for r in results if r["person"] in among][:hits]
                if snippet_cap is not None:
                    results = [{"name": r["name"], "person": r["person"], "source_id": r["source_id"],
                                "snippet": r["snippet"][:snippet_cap]} for r in results]
                return {"results": results} if results else {"results": [], "note": "No matches."}
            if name == "get_source":
                ref = str(args.get("person", ""))
                slug = self.store.resolve(ref)
                if not slug:
                    return {"error": f"No person matching {ref!r}."}
                record, text = self.store.get_source(slug, str(args.get("source_id", "")))
                if source_cap is not None and len(text) > source_cap:
                    text = text[:source_cap].rstrip() + "\n…(the rest of this source was cut to fit the local model)"
                about = self.sources_about(slug)
                where = (f"the newest of {len(about)} sources about this person" if about and record.id == about[-1]
                         else "not about this person, the AI model judged" if UNRELATED_MARK in text
                         else f"one of {len(about)} sources about this person")
                return {"person": slug, "source_id": record.id, "title": record.title, "added": record.created,
                        "which": where, "markdown": text}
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

    # ------------------------------------------------------ local lookups first
    def mentioned_people(self, text: str) -> list[str]:
        """People a question names, in reading order. Names and nicknames match ignoring case and accents
        ("abigail vo"); a one-word name only when written with a capital and nobody else's name has that word, so
        "Long" can be a person but "how long" is not."""
        people = self.store.list_people()
        plain = unicodedata.normalize("NFC", " ".join(text.split()))
        folded = fold(plain)
        owners: dict[str, set[str]] = {}
        for p in people:
            for term in (p.name, *p.aliases):
                for word in _WORD.findall(fold(term)):
                    owners.setdefault(word, set()).add(p.slug)
        spots: dict[str, int] = {}
        for p in people:
            for term in (p.name, *p.aliases):
                key = fold(" ".join(term.split()))
                one_word = " " not in key
                if not key or (one_word and (len(key) < MIN_NAME_CHARS or owners.get(key) != {p.slug})):
                    continue
                for m in re.finditer(r"(?<!\w)" + re.escape(key) + r"(?!\w)", folded):
                    if one_word and not (len(folded) == len(plain) and plain[m.start()].isupper()):
                        continue
                    spots[p.slug] = min(spots.get(p.slug, m.start()), m.start())
                    break
        return sorted(spots, key=spots.__getitem__)

    async def plan_searches(self, message: str, names: list[str] = ()) -> list[str]:
        """The keyword searches for a message. The local model picks the topics (grammar-constrained JSON, which
        small models get right far more often than a tool call) and translates them into the notes' language; a
        topic counts only if its words are in the message, since small models pad the list with the prompt's
        examples. Capitalised words that aren't people's ``names`` (VPBank, FPT) are searched too."""
        folded = " " + " ".join(_WORD.findall(fold(message))) + " "
        out: list[str] = []

        def add(q: str) -> None:
            q = " ".join(q.split())[:80]
            key = " ".join(_WORD.findall(fold(q)))
            if len(key) >= 3 and key not in _NO_SEARCH and key not in (" ".join(_WORD.findall(fold(x))) for x in out):
                out.append(q)

        try:
            plan = await local_llm.structured(self.settings, prompt=f"Message: {message}", schema=LookupPlan,
                                              system=LOOKUP_SYSTEM.format(language=self.settings.language),
                                              task="advisor", max_tokens=200)
            topics = plan.topics
        except Exception:  # noqa: BLE001 - planning is a help; the chat still runs without it
            topics = []
        for t in topics:
            if f" {' '.join(_WORD.findall(fold(t.words)))} " not in folded:
                continue
            add(t.translated or t.words)
            add(t.words)
        name_words = {w for n in names for w in _WORD.findall(fold(n))}
        for m in _WORD.finditer(message):
            w = m.group(0)
            starts_sentence = not message[: m.start()].strip() or message[: m.start()].rstrip()[-1] in ".?!:;\n"
            proper = sum(c.isupper() for c in w) >= 2 or (w[0].isupper() and not starts_sentence and w != "I")
            if proper and fold(w) not in name_words:
                add(w)
        return out[:MAX_PREFETCH_SEARCHES]

    def sources_asked_for(self, message: str, slug: str | None) -> list[str]:
        """The source ids a message asks about for this person: those it cites ("s3", "[s3]"), else their newest
        source when it asks about a note, source or quote. None without a person or a question about notes."""
        if not slug:
            return []
        cited = [f"s{int(n)}" for n in _CITED.findall(message)]
        if cited:
            return list(dict.fromkeys(cited))[:MAX_PREFETCH_SOURCES]
        if not _ASKS_FOR_NOTE.search(fold(message)):
            return []
        about = self.sources_about(slug)
        return about[-1:]

    def sources_about(self, slug: str) -> list[str]:
        """The person's source ids, oldest first, without those judged not to be about them."""
        out = []
        for record in self.store.list_sources(slug):
            try:
                _, text = self.store.get_source(slug, record.id)
            except StoreError:
                continue
            if UNRELATED_MARK not in text:
                out.append(record.id)
        return out

    async def local_lookups(self, messages: list[dict[str, str]],
                            focus: list[str]) -> tuple[list[str], list[str], list[tuple[str, str]]]:
        """What to look up before the local model answers the last message: the people it (or the message before)
        names, other than those in focus; the planned searches; and the sources it asks about, as (person, id)."""
        asks = [m.get("content") or "" for m in messages if m.get("role") != "assistant" and (m.get("content") or "").strip()]
        if not asks or (messages and messages[-1].get("role") == "assistant"):
            return [], [], []
        last, earlier = asks[-1], (asks[-2] if len(asks) > 1 else "")
        named = list(dict.fromkeys(self.mentioned_people(last) + self.mentioned_people(earlier)))
        in_focus = [s for s in dict.fromkeys(self.store.resolve(r) for r in focus[:MAX_FOCUS]) if s]
        people = [s for s in named if s not in in_focus][:MAX_PREFETCH_PEOPLE]
        names = [n for s in named for n in (self.store.get(s).name, *self.store.get(s).aliases)]
        about = (named or in_focus or [None])[0]  # whose note: the first person named, else the first in focus
        sources = [(about, sid) for sid in self.sources_asked_for(last, about)]
        if sources:
            # The note without that person's profile: next to the profile the small model answers from the profile
            # and ignores the note (0 of 3 runs, against 3 of 3 with the note alone). It can still read the profile.
            people = [s for s in people if s != about]
        return people, await self.plan_searches(last, names), sources

    # -------------------------------------------------------------------- chat
    async def chat(self, messages: list[dict[str, str]], focus: list[str]) -> AsyncIterator[dict[str, Any]]:
        if self.settings.uses_local("advisor"):
            people, searches, sources = await self.local_lookups(messages, focus)
            # A question that names people searches their notes only ("what does Akinaga like to drink?").
            within = {"people": people} if people else {}
            # The note asked about goes first: the small model weighs what it reads first.
            prefetch = ([("get_source", {"person": slug, "source_id": sid}) for slug, sid in sources]
                        + [("get_person_profile", {"person": slug}) for slug in people]
                        + [("search_notes", {"query": q, **within}) for q in searches])
            # An opened source takes its room from the profiles.
            profiles_share = LOCAL_PROFILES_SHARE - (LOCAL_SOURCE_SHARE / 2 if sources and people else 0)
            profile_cap = max(2_000, self.local_chars(profiles_share) // max(1, len(people)))
            source_cap = max(1_500, self.local_chars(LOCAL_SOURCE_SHARE) // max(1, len(sources)))
            hits_per_search = max(MIN_HITS_PER_SEARCH,
                                  self.local_chars(LOCAL_HITS_SHARE) // (LOCAL_SNIPPET_CHARS + 80) // max(1, len(searches)))

            def execute(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
                return self.execute_tool(name, args, profile_cap=profile_cap, hits=hits_per_search,
                                         snippet_cap=LOCAL_SNIPPET_CHARS, source_cap=source_cap), []

            # The local model also gets internet tools while online (unless SHOGAI_LOCAL_WEB=off).
            async for event in local_llm.tool_chat(
                self.settings,
                task="advisor",
                system=self.system_prompt(focus, local=True,
                                          share=LOCAL_PROMPT_SHARE_PREFETCH if prefetch else LOCAL_PROMPT_SHARE),
                declarations=TOOL_DECLARATIONS,
                messages=messages,
                execute=execute,
                label=self.tool_label,
                web=local_llm.web_tools_for(self.settings),
                prefetch=prefetch,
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
