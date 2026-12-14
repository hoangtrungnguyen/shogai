"""The backend as the macOS app runs it (desktop/): SHOGAI_DESKTOP and SHOGAI_PARENT_PID."""

import os
import signal
import subprocess
import sys
import time

import uvicorn

from shogai import main


def test_the_app_logs_no_request_lines(monkeypatch):
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs))
    monkeypatch.delenv("SHOGAI_PARENT_PID", raising=False)
    monkeypatch.setenv("SHOGAI_DESKTOP", "1")
    main.run()
    monkeypatch.delenv("SHOGAI_DESKTOP")
    main.run()
    assert calls[0]["access_log"] is False and calls[0]["timeout_graceful_shutdown"] == 5
    assert calls[1]["access_log"] is True and calls[1]["timeout_graceful_shutdown"] is None  # from source: as before


# A parent that starts a "server" (which watches it, then waits for SIGTERM) and prints its pid.
PARENT = r"""
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", sys.argv[1]], stdout=subprocess.PIPE, text=True)
print(child.pid, flush=True)
print(child.stdout.readline().strip(), flush=True)
import time; time.sleep(60)
"""
SERVER = r"""
import os, signal, sys, time
os.environ["SHOGAI_PARENT_PID"] = str(os.getppid())
from shogai import main
signal.signal(signal.SIGTERM, lambda *_: (print("stopping", flush=True), os._exit(0)))
main._exit_with_parent()
print("watching", flush=True)
time.sleep(60)
"""


def test_the_server_stops_when_the_app_dies():
    parent = subprocess.Popen([sys.executable, "-c", PARENT, SERVER], stdout=subprocess.PIPE, text=True,
                              cwd=os.path.dirname(os.path.dirname(__file__)))
    try:
        server = int(parent.stdout.readline())
        assert parent.stdout.readline().strip() == "watching"
        os.kill(server, 0)  # alive while the app is
        parent.kill()  # the app crashes or is killed with -9
        parent.wait()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(server, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            os.kill(server, signal.SIGKILL)
            raise AssertionError("the server kept running after its app died")
    finally:
        parent.kill()
