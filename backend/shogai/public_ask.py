"""Visitors' questions on the public page, answered by AI from your public notes (SHOGAI_PUBLIC_ASK, off by default).

The model gets the question and your public notes (``PublicFolder``), and no tools: nothing else in the data folder
can reach a visitor. Nobody needs a key, so the use is limited, per day:

- each visitor asks SHOGAI_PUBLIC_ASK_PER_VISITOR questions of at most MAX_QUESTION characters
- all visitors together use SHOGAI_PUBLIC_ASK_TOKENS tokens: questions, answers, and the notes sent along with them

Questions and answers are not saved. The day's counts are kept in data/public-ask.json, so a restart doesn't start the
day again; visitors' addresses are only there as hashes whose salt changes every day.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import math
import re
import secrets
import threading
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from google.genai import types

from . import local_llm, usage
from .config import Settings
from .prompts import PUBLIC_ASK_SYSTEM
from .store import atomic_write

if TYPE_CHECKING:  # pragma: no cover
    from .gemini import GeminiService
    from .public import PublicFile, PublicFolder

log = logging.getLogger("shogai")

COUNTS_FILE = "public-ask.json"
MAX_QUESTION = 500  # characters
MAX_NOTES = 3000  # characters of your notes sent with a question
MAX_OUTPUT = 800  # tokens the model may write for one answer, its thinking included
MIN_OUTPUT = 300  # with less than this left for an answer, the day's tokens count as used up
PIECE = 700  # characters: long notes are cut into pieces of this size to pick from
TASK = "public_ask"  # in the usage log

_HEADING_RE = re.compile(r"^(?=#{1,6}[ \t])", re.M)
_WORD_RE = re.compile(r"\w{2,}")


class AskError(Exception):
    """Why a question gets no answer, in words for the visitor."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ the notes sent with a question

def _pieces(text: str) -> list[str]:
    """Sections of a note, the long ones split between paragraphs (and a paragraph over PIECE characters cut)."""
    out: list[str] = []
    for section in _HEADING_RE.split(text):
        current = ""
        for paragraph in re.split(r"\n\s*\n", section.strip()):
            for start in range(0, len(paragraph), PIECE):
                part = paragraph[start:start + PIECE]
                if current and len(current) + len(part) > PIECE:
                    out.append(current)
                    current = ""
                current = f"{current}\n\n{part}" if current else part
        if current:
            out.append(current)
    return out


def pick_notes(files: list["PublicFile"], question: str, limit: int = MAX_NOTES) -> str:
    """Your public notes; when they are longer than `limit`, their beginning and the parts that share the most (and
    the rarest) words with the question."""
    pieces = [(f.title, piece) for f in files for piece in _pieces(f.body)]
    words = [set(_WORD_RE.findall(piece.casefold())) for _, piece in pieces]
    found_in = Counter(word for piece_words in words for word in piece_words)
    asked = set(_WORD_RE.findall(question.casefold()))
    score = [sum(math.log(1 + len(pieces) / found_in[w]) for w in asked & piece_words) for piece_words in words]
    chosen: list[int] = []
    size = 0
    for i in sorted(range(len(pieces)), key=lambda i: (i != 0, -score[i], i)):
        if size + len(pieces[i][1]) <= limit:
            chosen.append(i)
            size += len(pieces[i][1])
    out: list[str] = []
    title = None
    for i in sorted(chosen):
        if pieces[i][0] != title:
            title = pieces[i][0]
            out.append(f"=== {title} ===")
        out.append(pieces[i][1])
    return "\n\n".join(out)


def estimate_tokens(text: str) -> int:
    """More than the tokens your notes really take: English has about 4 characters per token, and letters outside
    ASCII, which split into more tokens, count as one each."""
    plain = sum(c.isascii() for c in text)
    return plain // 3 + len(text) - plain


# ------------------------------------------------------------------ the limits

@dataclass(frozen=True)
class Place:
    """Room set aside for one question."""

    day: str
    visitor: str  # hashed
    left: int  # questions this visitor has left today
    tokens: int  # set aside: the most this question should take
    output: int  # the part of it for the answer


class Limits:
    """What visitors used today. The file is read every time, so a second process shares the count."""

    def __init__(self, path: Path, per_visitor: int, tokens: int):
        self.path, self.per_visitor, self.tokens = path, per_visitor, tokens
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        today = date.today().isoformat()
        fresh = {"date": today, "salt": secrets.token_hex(16), "questions": 0, "tokens": 0, "visitors": {}}
        if not self.path.is_file():
            return fresh
        try:
            counts = json.loads(self.path.read_text(encoding="utf-8"))
            return counts if counts["date"] == today else fresh
        except (ValueError, KeyError, TypeError):
            # Without a count there is no limit, so today counts as used up.
            log.warning("Public page: %s is damaged; visitors can ask again tomorrow.", self.path)
            return {**fresh, "tokens": self.tokens}

    def _save(self, counts: dict[str, Any]) -> None:
        atomic_write(self.path, json.dumps(counts, indent=2) + "\n")

    def today(self) -> dict[str, int]:
        with self._lock:
            counts = self._load()
        return {"questions": counts["questions"], "tokens": counts["tokens"]}

    def reserve(self, address: str, prompt_tokens: int) -> Place:
        """Set aside the most a question can take before it is asked, so that questions arriving at the same moment
        can't go over the limit together."""
        with self._lock:
            counts = self._load()
            visitor = hashlib.sha256((counts["salt"] + _network(address)).encode()).hexdigest()[:16]
            asked = counts["visitors"].get(visitor, 0)
            if asked >= self.per_visitor:
                raise AskError(429, f"You have asked your {self.per_visitor} questions for today. Come back tomorrow.")
            output = min(MAX_OUTPUT, self.tokens - counts["tokens"] - prompt_tokens)
            if output < MIN_OUTPUT:
                raise AskError(429, "The questions for today are used up. Come back tomorrow.")
            place = Place(counts["date"], visitor, self.per_visitor - asked - 1, prompt_tokens + output, output)
            counts["visitors"][visitor] = asked + 1
            counts["questions"] += 1
            counts["tokens"] += place.tokens
            self._save(counts)
        return place

    def settle(self, place: Place, used: int) -> None:
        """Replace what was set aside with the tokens really used; 0 when the model never answered, which gives the
        visitor their question back too."""
        with self._lock:
            counts = self._load()
            if counts["date"] != place.day:
                return  # a new day has begun, with new counts
            counts["tokens"] += used - place.tokens
            if not used:
                counts["questions"] -= 1
                counts["visitors"][place.visitor] -= 1
                if not counts["visitors"][place.visitor]:
                    del counts["visitors"][place.visitor]
            self._save(counts)


def _network(address: str) -> str:
    """The visitor's address; for IPv6 its /64 network, as one home or phone has all the addresses in it."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((int(ip), 64), strict=False))
    return str(ip)


# ------------------------------------------------------------------ asking

class PublicAsk:
    def __init__(self, settings: Settings, folder: "PublicFolder", gem: "GeminiService"):
        self.settings, self.folder, self.gem = settings, folder, gem
        self.limits = Limits(settings.data_dir / COUNTS_FILE, settings.public_ask_per_visitor,
                             settings.public_ask_tokens)

    def info(self) -> dict[str, int]:
        """What the public page tells visitors."""
        return {"per_visitor": self.limits.per_visitor, "max_chars": MAX_QUESTION}

    def status(self) -> dict[str, int]:
        """What the About me page tells you."""
        return {**self.limits.today(), "token_limit": self.limits.tokens, "per_visitor": self.limits.per_visitor}

    async def answer(self, question: str, address: str) -> tuple[AsyncIterator[str], int]:
        """The answer, piece by piece, and how many questions this visitor has left today. Returns once the model has
        begun to answer; raises AskError when there will be no answer."""
        if not question:
            raise AskError(400, "Write a question first.")
        if len(question) > MAX_QUESTION:
            raise AskError(413, f"A question can have at most {MAX_QUESTION} characters.")
        files = self.folder.files()
        if not files:
            raise AskError(404, "Nothing is published here yet, so there is nothing to ask about.")
        owner = self.folder.owner()
        system = PUBLIC_ASK_SYSTEM.format(owner=owner["name"] or "the owner of this page",
                                          headline=owner["headline"] or "(none)",
                                          notes=pick_notes(files, question))
        # A token is never shorter than a byte, so nobody can write a question that takes more than its bytes.
        place = self.limits.reserve(address, estimate_tokens(system) + len(question.encode()) + 20)
        pieces = self._ask(question, system, place)
        try:
            first = await anext(pieces)
        except StopAsyncIteration:
            raise AskError(503, "The AI had no answer to that. Try asking it differently.") from None
        except Exception as exc:  # noqa: BLE001 — the visitor isn't told about your set-up; the log is
            log.warning("Public page: a question could not be answered: %s", exc)
            raise AskError(503, "The AI can't answer right now. Try again later.") from exc

        async def rest() -> AsyncIterator[str]:
            async with aclosing(pieces):
                yield first
                async for piece in pieces:
                    yield piece

        return rest(), place.left

    async def _ask(self, question: str, system: str, place: Place) -> AsyncIterator[str]:
        """Stream the model's answer, then count what it took. If a visitor leaves early, the provider never says how
        much that was, and everything set aside stays counted."""
        tokens: dict[str, int | None] = {}
        failed = started = False
        try:
            async with aclosing(self._model(question, system, place.output, tokens)) as pieces:
                async for piece in pieces:
                    started = True
                    yield piece
        except Exception:
            failed = True
            raise
        finally:
            used = tokens.get("total_tokens") or sum(tokens.get(k) or 0 for k in ("input_tokens", "output_tokens"))
            if used or (failed and not started):
                self.limits.settle(place, used)

    async def _model(self, question: str, system: str, max_tokens: int,
                     tokens: dict[str, int | None]) -> AsyncIterator[str]:
        """The provider chosen for reply drafts, which are also written from your public notes. Fills in `tokens`."""
        if self.settings.uses_local("reply"):
            stream = local_llm.stream_text(self.settings, prompt=question, system=system, task=TASK,
                                           max_tokens=max_tokens, on_usage=tokens.update)
            async with aclosing(stream):
                async for piece in stream:
                    yield piece
            return
        config = types.GenerateContentConfig(system_instruction=system, max_output_tokens=max_tokens)
        chunks = await self.gem.stream(model=self.settings.model_advisor, contents=question, config=config,
                                       thinking="low", task=TASK)
        async with aclosing(chunks):
            async for chunk in chunks:
                if chunk.usage_metadata is not None:
                    tokens.update(usage.gemini_tokens(chunk.usage_metadata))
                if chunk.text:
                    yield chunk.text
