"""Keeping personal data where it belongs: in the data folder, not in caches, logs or other servers (TSK-009.8).

- Every API answer carries `Cache-Control: no-store`. Profiles, notes and photos come from /api; without it the Mac
  app's WebKit (and a browser) keeps copies of photos in its disk cache (~/Library/Caches/app.shogai.Shogai), out of
  reach of the backups, the import and the deletion of a person.
- The UI page gets a Content-Security-Policy that lets it load scripts, styles, images, sounds and data from this
  server only (plus the data: and blob: URLs it makes itself). A remote image in a note, such as a tracking pixel or a
  photo linked from the web, is not fetched: opening a profile contacts nobody. Links still open, in the browser.
- The Mac app's log (SHOGAI_DESKTOP) hides exception messages, which can quote what failed (a line of a note, a name,
  a model's answer); the traceback still shows the type and where it was raised.
"""

from __future__ import annotations

import copy
import logging
import sys
import threading
import traceback
from types import TracebackType

from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import DefaultFormatter

CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",  # style attributes; a style can load nothing that img-src and font-src forbid
    "img-src 'self' data: blob:",  # data: is the favicon, blob: the preview of a photo before it is consumed
    "media-src 'self' blob:",  # blob: plays back a voice note before it is consumed
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "frame-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


class NoStoreMiddleware:
    """`Cache-Control: no-store` on every /api answer (plain ASGI, so streamed answers pass untouched)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)

        async def send_no_store(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                message = {**message, "headers": [*headers, (b"cache-control", b"no-store")]}
            await send(message)

        return await self.app(scope, receive, send_no_store)


def _type_name(exc: BaseException) -> str:
    kind = type(exc)
    return kind.__qualname__ if kind.__module__ in ("builtins", "__main__") else f"{kind.__module__}.{kind.__qualname__}"


def hidden_traceback(exc: BaseException) -> str:
    """exc's traceback, and those of the exceptions it chains, with each message replaced by its length."""
    parts: list[str] = []
    seen: set[int] = set()

    def walk(e: BaseException) -> None:
        seen.add(id(e))
        if e.__cause__ is not None and id(e.__cause__) not in seen:
            walk(e.__cause__)
            parts.append("\nThe above exception was the direct cause of the following exception:\n\n")
        elif e.__context__ is not None and not e.__suppress_context__ and id(e.__context__) not in seen:
            walk(e.__context__)
            parts.append("\nDuring handling of the above exception, another exception occurred:\n\n")
        if e.__traceback__ is not None:
            parts.append("Traceback (most recent call last):\n")
            parts.extend(traceback.StackSummary.extract(traceback.walk_tb(e.__traceback__)).format())
        try:
            length = len(str(e))
        except Exception:  # noqa: BLE001 — a broken __str__ must not break the log
            length = -1
        hidden = "" if length == 0 else f": (message hidden, {length} characters)" if length > 0 else ": (message hidden)"
        parts.append(f"{_type_name(e)}{hidden}\n")

    walk(exc)
    return "".join(parts).rstrip("\n")


def _format_hidden(ei: tuple[type[BaseException], BaseException, TracebackType | None]) -> str:
    return hidden_traceback(ei[1]) if ei[1] is not None else ""


class PrivateFormatter(logging.Formatter):
    """A formatter whose tracebacks hide exception messages."""

    def formatException(self, ei) -> str:  # noqa: N802 — logging's name
        return _format_hidden(ei)


class PrivateUvicornFormatter(DefaultFormatter):
    """uvicorn's own format ("INFO:     ..."), with tracebacks that hide exception messages."""

    def formatException(self, ei) -> str:  # noqa: N802
        return _format_hidden(ei)


def app_log_config() -> dict:
    """uvicorn's logging, for the Mac app: every traceback hides its messages. The app's and the libraries' loggers
    print warnings as before ("%(message)s"), now through the same kind of formatter."""
    config = copy.deepcopy(LOGGING_CONFIG)
    config["formatters"]["default"]["()"] = f"{__name__}.PrivateUvicornFormatter"
    config["formatters"]["plain"] = {"()": f"{__name__}.PrivateFormatter", "fmt": "%(message)s"}
    config["handlers"]["plain"] = {"formatter": "plain", "class": "logging.StreamHandler", "stream": "ext://sys.stderr"}
    config["root"] = {"handlers": ["plain"], "level": "WARNING"}
    return config


def log_uncaught_exceptions() -> None:
    """Exceptions nothing catches (the main thread, other threads) go to the log like the rest, messages hidden."""
    log = logging.getLogger("shogai")

    def main_hook(kind, exc, tb) -> None:
        log.critical("Uncaught exception.", exc_info=(kind, exc, tb))

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            log.error("Uncaught exception in thread %s.", getattr(args.thread, "name", "?"),
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = main_hook
    threading.excepthook = thread_hook
