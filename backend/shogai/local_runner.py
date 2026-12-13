"""Start, stop and restart the local model (./scripts/local-llm.sh) from the Models page.

llama-server fixes its context window when it starts, so a new size means a restart. The server runs in a session
of its own, so it keeps running when the backend restarts (hot reload, deploy); the page's Stop button ends it.
Only a llama-server process is ever stopped: another program on the port is reported, not touched.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import config
from .config import PROJECT_DIR, Settings

SCRIPT = PROJECT_DIR / "scripts" / "local-llm.sh"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DOCKER_HOST = "host.docker.internal"
IN_DOCKER = Path("/.dockerenv").exists()

# Context sizes offered on the Models page, with the peak RAM measured for each (Qwen3.5-0.8B Q4_K_M with its F16
# vision projector, as ./scripts/local-llm.sh starts it; Apple M4, Metal; weights included). The budget is 1 GB: with
# the projector every size is over it (TSK-009, docs/macos-packaging.md).
# Measured 2026-12-13 with python3 scripts/local-llm-bench.py --ctx 4096,8192,16384,32768.
CONTEXT_OPTIONS: list[dict[str, Any]] = [
    {"tokens": 4096, "ram_mb": 1033},
    {"tokens": 8192, "ram_mb": 1082},
    {"tokens": 16384, "ram_mb": 1189},
    {"tokens": 32768, "ram_mb": 1390},
]
RAM_BUDGET_MB = 1000
STOP_WAIT_S = 10


class RunnerError(RuntimeError):
    pass


def _pids_listening(port: int) -> list[int]:
    try:
        out = subprocess.run(["lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit()]


def _command(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True,
                              timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


class LocalRunner:
    def __init__(self, settings: Settings, script: Path = SCRIPT):
        self.settings = settings
        self.script = script
        self.log_path = settings.data_dir / "logs" / "local-llm.log"
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ state
    @property
    def port(self) -> int | None:
        url = urlparse(self.settings.local_llm_url)
        if url.hostname not in LOCAL_HOSTS:
            return None
        return url.port or (443 if url.scheme == "https" else 80)

    def _elsewhere(self, verb: str) -> str:
        """Why the model at SHOGAI_LOCAL_LLM_URL can't be managed from here."""
        if IN_DOCKER or urlparse(self.settings.local_llm_url).hostname == DOCKER_HOST:
            return (f"Shōgai runs in Docker and the local model on the host computer, so {verb} it there: "
                    "./scripts/docker.sh deploy and ./scripts/local.sh start it when a job uses it.")
        return f"SHOGAI_LOCAL_LLM_URL points to another machine; {verb} the model there."

    def unavailable(self) -> str | None:
        """Why the app can't start the local model here, or None."""
        if self.port is None:
            return self._elsewhere("start")
        if not self.script.is_file():
            return f"{self.script.name} is missing (the app runs from a build without the scripts folder)."
        if config.bundled_program("llama-server") is None and shutil.which("llama-server") is None:
            return "llama.cpp is not installed: brew install llama.cpp"
        return None

    def state(self) -> dict[str, Any]:
        proc = self.proc
        running = proc is not None and proc.poll() is None
        failed = proc is not None and not running and proc.returncode not in (0, -signal.SIGTERM, -signal.SIGKILL)
        return {
            "can_manage": self.unavailable() is None,
            "unavailable": self.unavailable(),
            "started_here": running,  # this backend started it and it hasn't exited
            "exit_code": None if running or proc is None else proc.returncode,
            "log_tail": self.log_tail() if failed else None,
            "options": [dict(o, over_budget=o["ram_mb"] > RAM_BUDGET_MB) for o in CONTEXT_OPTIONS],
            "budget_mb": RAM_BUDGET_MB,
        }

    def log_tail(self, lines: int = 12) -> str:
        try:
            return "\n".join(self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    # ---------------------------------------------------------------- control
    def stop(self) -> None:
        """Stop the local model: the process this backend started, and any llama-server on the port."""
        if self.port is None:
            raise RunnerError(self._elsewhere("stop"))
        with self._lock:
            self._stop()

    def _stop(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:  # e.g. still downloading, not listening yet
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        pids = _pids_listening(self.port)
        for pid in pids:
            name = _command(pid)
            if "llama-server" not in name:
                raise RunnerError(f"Port {self.port} is used by another program ({name or 'unknown'}, pid {pid}); "
                                  "the app only stops llama-server.")
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + STOP_WAIT_S
        while time.monotonic() < deadline and (_pids_listening(self.port) or (proc and proc.poll() is None)):
            time.sleep(0.2)
        for pid in _pids_listening(self.port):  # didn't stop in time
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        if self.settings.choices is not None:
            self.settings.choices.set_live_context(None)

    def start(self, context: int) -> None:
        """(Re)start the local model with a context window of ``context`` tokens; returns once it is launched.
        The model loads in a few seconds (the first start downloads it); the Models page polls until it answers."""
        reason = self.unavailable()
        if reason:
            raise RunnerError(reason)
        if context not in {o["tokens"] for o in CONTEXT_OPTIONS}:
            raise RunnerError(f"Unsupported context size {context}; choose one of "
                              f"{', '.join(str(o['tokens']) for o in CONTEXT_OPTIONS)}.")
        with self._lock:
            self._stop()
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "SHOGAI_LOCAL_LLM_CTX": str(context), "SHOGAI_LOCAL_LLM_PORT": str(self.port)}
            with open(self.log_path, "w", encoding="utf-8") as log:
                self.proc = subprocess.Popen([str(self.script), "serve"], env=env, stdout=log,
                                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             cwd=str(PROJECT_DIR), start_new_session=True)
            if self.settings.choices is not None:
                self.settings.choices.set_context(context)
