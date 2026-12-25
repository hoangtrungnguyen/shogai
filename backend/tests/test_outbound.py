"""Reply drafts through your own outbound-router server (SHOGAI_OUTBOUND_CLIENT)."""

import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shogai import outbound
from shogai.gemini import GeminiError
from shogai.main import create_app
from shogai.model_choices import snapshot
from shogai.public import RequestQueue
from shogai.usage import read_rows


class NoGemini:
    """Without a key; any call is a mistake."""

    configured = False


@pytest.fixture
def client_program(tmp_path):
    """Stands in for outbound-client: keeps what it was given, then does what the test says."""
    path = tmp_path / "outbound client"  # a space, as in "New Volume"

    def make(then):
        path.write_text(f'#!/bin/sh\ncat > "$0.stdin"\nprintf "%s\\n" "$@" > "$0.args"\n{then}\n')
        path.chmod(0o755)
        return str(path)

    make.stdin = lambda: (tmp_path / "outbound client.stdin").read_text(encoding="utf-8")
    make.args = lambda: (tmp_path / "outbound client.args").read_text().splitlines()
    return make


def write(settings, rel, text):
    path = settings.public_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def ask(settings, question="Trà nào ngon?"):
    queue = RequestQueue(settings.data_dir / "requests", settings.data_dir / ".trash")
    [record] = queue.add_from_relay([{"id": "q_0000000000000001", "key_id": "k_00000000000000aa", "name": "alice",
                                      "question": question, "created": "2026-12-25T06:00:00+00:00"}])
    return record.id


def draft(settings, request_id, **body):
    with TestClient(create_app(settings=settings, gemini=NoGemini())) as c:
        return c.post(f"/api/requests/{request_id}/draft", json=body)


def test_a_draft_comes_from_your_server_with_public_notes_only(settings, store, client_program):
    store.create("Zebediah Quux")  # someone in the private circle
    write(settings, "about.md", "---\nname: Trung\n---\n\nI like sencha.\n")
    write(settings, "later.md", "---\ndraft: true\n---\n\nMy salary.\n")
    program = client_program("echo '  Sencha, trà xanh.  '")
    on = settings.with_overrides(outbound_client=program, outbound_dir="/keys of mine")
    response = draft(on, ask(on), instructions="Be brief.")
    assert response.status_code == 200 and response.json() == {"draft": "Sencha, trà xanh."}
    assert client_program.args() == ["--dir", "/keys of mine", "send"]  # nothing private among the arguments
    prompt = client_program.stdin()
    for part in ("Trung", "I like sencha.", "Trà nào ngon?", "Be brief.", "MESSAGE FROM: alice"):
        assert part in prompt
    for private in ("Zebediah", "salary"):
        assert private not in prompt
    [row] = read_rows(on.usage_log_path)
    assert (row["provider"], row["task"], row["status"]) == ("server", "public_reply", "ok")


def test_nothing_changes_without_it(settings):
    response = draft(settings.with_overrides(gemini_api_key=None), ask(settings))
    assert response.status_code == 503 and "GEMINI_API_KEY" in response.json()["detail"]


@pytest.mark.parametrize("then, reason", [
    ("echo 'Error: the server refused: you are not registered there' >&2; echo >&2; echo 'Caused by:' >&2; exit 1",
     "Your server: the server refused: you are not registered there"),
    ("exit 1", "Your server: no reason given"),
    ("true", "Your server returned an empty answer."),
])
def test_you_are_told_what_went_wrong(settings, client_program, then, reason):
    on = settings.with_overrides(outbound_client=client_program(then))
    response = draft(on, ask(on))
    assert response.status_code == 502 and response.json()["detail"] == reason
    assert read_rows(on.usage_log_path)[0]["status"] == "error"


def test_a_missing_program_and_offline_mode(settings, client_program):
    gone = settings.with_overrides(outbound_client="/nowhere/outbound-client")
    request_id = ask(settings)
    assert "Check SHOGAI_OUTBOUND_CLIENT" in draft(gone, request_id).json()["detail"]
    offline = settings.with_overrides(outbound_client=client_program("echo hi"), offline=True)
    assert "SHOGAI_OFFLINE" in draft(offline, request_id).json()["detail"]
    with pytest.raises(FileNotFoundError):
        client_program.stdin()  # it never ran


async def test_a_program_that_hangs_is_stopped(settings, client_program, monkeypatch, tmp_path):
    monkeypatch.setattr(outbound, "TIMEOUT_S", 0.5)
    on = settings.with_overrides(outbound_client=client_program('echo $$ > "$0.pid"; exec sleep 60'))
    with pytest.raises(GeminiError, match="in time"):
        await outbound.send(on, "hi", task="public_reply")
    pid = int((tmp_path / "outbound client.pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    waiting = asyncio.create_task(outbound.send(on, "hi", task="public_reply"))
    await asyncio.sleep(0.2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting


def test_a_prompt_always_fits_the_ai_server():
    def note(body):
        return SimpleNamespace(title="About", body=body)

    long = "\n\n".join(f"## Part {n}\n\n{'Tôi thích uống trà và làm phần mềm. ' * 12}" for n in range(60))
    prompt = outbound.fit_prompt("Trung", [note(f"{long}\n\n## Kyoto\n\nI sang in Kyoto.")], "What about Kyoto?", "TASK")
    assert len(prompt) <= outbound.MAX_PROMPT and outbound.estimate_tokens(prompt) <= outbound.MAX_TOKENS
    assert "I sang in Kyoto." in prompt and prompt.endswith("TASK")
    assert "(no public notes yet)" in outbound.fit_prompt("Trung", [], "Hi?", "TASK")
    with pytest.raises(GeminiError, match="too long"):
        outbound.fit_prompt("Trung", [note("Hi.")], "Hi?", "ế" * 4000)


async def test_the_models_page_says_so(settings, client_program):
    on = settings.with_overrides(outbound_client=client_program("echo hi"))
    [reply] = [job for job in (await snapshot(on))["jobs"] if job["job"] == "reply"]
    assert "through your own server" in reply["description"]
