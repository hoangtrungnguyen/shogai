"""Reply drafts written by your own AI, through your outbound-router server (SHOGAI_OUTBOUND_CLIENT).

outbound-router sends requests on to an AI, but only for devices that registered with it and hold the same key as the
server. This app is such a device: it runs the ``outbound-client`` program, which encrypts the prompt with that key.
The prompt goes in through standard input, so other users of this computer don't see it among the running programs.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING

from . import usage
from .config import Settings, offline_message
from .gemini import GeminiError
from .prompts import REPLY_DRAFT_SYSTEM
from .public_ask import estimate_tokens, pick_notes

if TYPE_CHECKING:  # pragma: no cover
    from .public import PublicFile

MAX_PROMPT = 10_000  # characters the AI server takes from a partner
# The AI server's model reads 4096 tokens, 800 of them for the draft. A longer prompt would lose its beginning, which
# holds the rules, without anyone noticing.
MAX_TOKENS = 3_200
NOTES = (8_000, 5_000, 3_000, 1_500)  # characters of your public notes to try, until the prompt fits
TIMEOUT_S = 5 * 60  # loading the model can take a minute or more


def fit_prompt(owner: str, files: list["PublicFile"], question: str, task: str) -> str:
    """The instructions, as much of your public notes as fits (the parts closest to the question) and the task."""
    for limit in NOTES:
        notes = pick_notes(files, question, limit) or "(no public notes yet)"
        prompt = f"{REPLY_DRAFT_SYSTEM.format(owner=owner, notes=notes)}\n\n{task}"
        if len(prompt) <= MAX_PROMPT and estimate_tokens(prompt) <= MAX_TOKENS:
            return prompt
    raise GeminiError("This question is too long for your AI server. Write the reply yourself, or unset "
                      "SHOGAI_OUTBOUND_CLIENT to draft with the model chosen on the Models page.")


async def send(settings: Settings, prompt: str, *, task: str) -> str:
    """The AI's answer to a prompt. Problems are raised as a GeminiError, worded for the user."""
    if settings.offline:
        raise GeminiError(offline_message("your server"))
    started = time.monotonic()
    error: BaseException | None = None
    try:
        return await _run(settings, prompt)
    except GeminiError as exc:
        error = exc
        raise
    finally:
        usage.record(settings.usage_log_path, provider="server", model="outbound-router", task=task,
                     duration_s=time.monotonic() - started, error=error)


async def _run(settings: Settings, prompt: str) -> str:
    client = settings.outbound_client or ""
    folder = ["--dir", settings.outbound_dir] if settings.outbound_dir else []
    pipe = asyncio.subprocess.PIPE
    try:
        process = await asyncio.create_subprocess_exec(client, *folder, "send", stdin=pipe, stdout=pipe, stderr=pipe)
    except OSError as exc:
        raise GeminiError(f"Couldn't run {client}: {exc.strerror}. Check SHOGAI_OUTBOUND_CLIENT in backend/.env.") from exc
    try:
        out, err = await asyncio.wait_for(process.communicate(prompt.encode()), TIMEOUT_S)
    except TimeoutError as exc:
        raise GeminiError("Your server didn't answer in time. Try again.") from exc
    finally:
        if process.returncode is None:  # timed out, or the page was closed
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        reason = err.decode("utf-8", "replace").strip().splitlines() or ["no reason given"]
        raise GeminiError(f"Your server: {reason[0].removeprefix('Error: ')}")
    text = out.decode("utf-8", "replace").strip()
    if not text:
        raise GeminiError("Your server returned an empty answer.")
    return text
