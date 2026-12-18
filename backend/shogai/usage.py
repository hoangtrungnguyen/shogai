"""Token-usage log: one CSV row per call to a model provider (Gemini, the vision API).

Columns are normalised across providers:
- input_tokens     tokens sent (prompt, files, tool results)
- output_tokens    every token the model generated and you pay for as output, reasoning included
- reasoning_tokens the part of output_tokens spent thinking (blank if the provider doesn't say)
- total_tokens     as the provider reports it
Logging never breaks a call: a write failure only produces a warning.

A listener registered for a log (on_record) hears each call's task and provider: the opt-in weekly usage counts
(shogai/feedback.py) count model calls through it.
"""

from __future__ import annotations

import csv
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

FIELDS = [
    "timestamp",
    "provider",
    "model",
    "task",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "total_tokens",
    "duration_ms",
    "status",
    "error",
]

_lock = threading.Lock()
_listeners: dict[str, Callable[[str, str], Any]] = {}


def on_record(path: Path, listener: Callable[[str, str], Any] | None) -> None:
    """Call listener(task, provider) for every call recorded in the log at `path`; None stops it."""
    if listener is None:
        _listeners.pop(str(path), None)
    else:
        _listeners[str(path)] = listener


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _sum(*values: int | None) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def gemini_tokens(usage: Any) -> dict[str, int | None]:
    """Counts from a google-genai `usage_metadata` (None-safe)."""
    if usage is None:
        return {}
    prompt = _int(getattr(usage, "prompt_token_count", None))
    tool_prompt = _int(getattr(usage, "tool_use_prompt_token_count", None))
    candidates = _int(getattr(usage, "candidates_token_count", None))
    thoughts = _int(getattr(usage, "thoughts_token_count", None))
    return {
        "input_tokens": _sum(prompt, tool_prompt),
        # Gemini reports thinking separately from the answer; both are billed as output.
        "output_tokens": _sum(candidates, thoughts),
        "reasoning_tokens": thoughts,
        "total_tokens": _int(getattr(usage, "total_token_count", None)),
    }


def openai_tokens(usage: Any) -> dict[str, int | None]:
    """Counts from an OpenAI-compatible `usage` object (None-safe)."""
    if usage is None:
        return {}
    details = getattr(usage, "completion_tokens_details", None)
    return {
        "input_tokens": _int(getattr(usage, "prompt_tokens", None)),
        "output_tokens": _int(getattr(usage, "completion_tokens", None)),  # already includes reasoning
        "reasoning_tokens": _int(getattr(details, "reasoning_tokens", None)) if details else None,
        "total_tokens": _int(getattr(usage, "total_tokens", None)),
    }


def record(
    path: Path | None,
    *,
    provider: str,
    model: str,
    task: str,
    tokens: dict[str, int | None] | None = None,
    duration_s: float | None = None,
    error: BaseException | str | None = None,
) -> None:
    if path is None:
        return
    tokens = tokens or {}
    message = ""
    if error is not None:
        message = " ".join(str(error).split())[:300]
    row = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "provider": provider,
        "model": model,
        "task": task or "other",
        "input_tokens": tokens.get("input_tokens"),
        "output_tokens": tokens.get("output_tokens"),
        "reasoning_tokens": tokens.get("reasoning_tokens"),
        "total_tokens": tokens.get("total_tokens"),
        "duration_ms": round(duration_s * 1000) if duration_s is not None else None,
        "status": "error" if error is not None else "ok",
        "error": message,
    }
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            new = not path.exists() or path.stat().st_size == 0
            with path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow(row)
    except OSError as exc:
        log.warning("Could not write token usage to %s: %s", path, exc)
    listener = _listeners.get(str(path))
    if listener is not None:
        try:
            listener(row["task"], provider)
        except Exception:  # noqa: BLE001 — counting never breaks a call
            log.warning("Could not count a model call.")


# ------------------------------------------------------------------ reading
NUMERIC = ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "duration_ms")


def read_rows(path: Path) -> list[dict[str, Any]]:
    """All logged calls, oldest first; numbers parsed, blanks as None."""
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with _lock, path.open(newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            row: dict[str, Any] = {k: (raw.get(k) or "") for k in FIELDS}
            for key in NUMERIC:
                try:
                    row[key] = int(row[key]) if row[key] != "" else None
                except ValueError:
                    row[key] = None
            out.append(row)
    return out


def _group(rows: list[dict[str, Any]], key) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = key(row)
        g = groups.setdefault(name, {"key": name, "calls": 0, "errors": 0, **{k: 0 for k in NUMERIC}})
        g["calls"] += 1
        g["errors"] += row["status"] == "error"
        for k in NUMERIC:
            g[k] += row[k] or 0
    return sorted(groups.values(), key=lambda g: g["total_tokens"], reverse=True)


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def summary(path: Path, limit: int = 200, since: datetime | None = None) -> dict[str, Any]:
    """Totals per model, task, day and hour (local time of the log), plus recent calls.

    `since` keeps only calls at or after that moment.
    """
    rows = read_rows(path)
    if since is not None:
        since = since if since.tzinfo else since.astimezone()
        rows = [r for r in rows if (t := _parse_time(r["timestamp"])) is not None and t >= since]
    (overall,) = _group(rows, lambda r: "all") or [
        {"key": "all", "calls": 0, "errors": 0, **{k: 0 for k in NUMERIC}}
    ]
    return {
        "path": str(path),
        "overall": overall,
        "by_model": _group(rows, lambda r: f"{r['provider']} · {r['model']}"),
        "by_task": _group(rows, lambda r: r["task"]),
        "by_day": sorted(_group(rows, lambda r: r["timestamp"][:10]), key=lambda g: g["key"], reverse=True),
        "by_hour": sorted(_group(rows, lambda r: r["timestamp"][:13]), key=lambda g: g["key"], reverse=True),
        "recent": list(reversed(rows[-limit:])) if limit > 0 else [],
    }
