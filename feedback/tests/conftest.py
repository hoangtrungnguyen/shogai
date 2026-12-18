"""Tests run against the Firestore emulator, never a real project: the one FIRESTORE_EMULATOR_HOST names, or one this
fixture starts with `gcloud emulators firestore start` (gcloud components install cloud-firestore-emulator). Each test
writes to collections of its own (a random prefix), so tests never see each other's documents."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import time
import uuid

import httpx
import pytest

PROJECT = "shogai-feedback-test"  # an emulator project: never exists in Google Cloud


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _answers(host: str) -> bool:
    try:
        return httpx.get(f"http://{host}/", timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="session")
def emulator():
    host = os.environ.get("FIRESTORE_EMULATOR_HOST")
    proc = None
    if not host:
        gcloud = shutil.which("gcloud")
        if not gcloud:
            pytest.fail("The tests need the Firestore emulator: install gcloud and "
                        "`gcloud components install cloud-firestore-emulator`, or set FIRESTORE_EMULATOR_HOST.")
        host = f"127.0.0.1:{_free_port()}"
        env = {**os.environ, "CLOUDSDK_CORE_DISABLE_PROMPTS": "1", "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
               "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true"}
        proc = subprocess.Popen([gcloud, "emulators", "firestore", "start", f"--host-port={host}",
                                 f"--project={PROJECT}"], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 60
        while not _answers(host):
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"The Firestore emulator did not start on {host}.")
            time.sleep(0.3)
    os.environ["FIRESTORE_EMULATOR_HOST"] = host
    yield host
    if proc is not None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
    else:
        httpx.delete(f"http://{host}/emulator/v1/projects/{PROJECT}/databases/(default)/documents", timeout=10)


@pytest.fixture
def settings(emulator):
    from shogai_feedback.settings import Settings

    def make(**overrides):
        return Settings(project=PROJECT, collection_prefix=f"t{uuid.uuid4().hex[:10]}_", **overrides)

    return make


@pytest.fixture
def store(settings):
    from shogai_feedback.app import make_store

    assert os.environ.get("FIRESTORE_EMULATOR_HOST"), "never a real Firestore"
    return make_store(settings())
