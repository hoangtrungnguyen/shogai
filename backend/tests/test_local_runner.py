"""Starting and stopping the local model from the Models page, with a stand-in script instead of llama-server."""

import os
import socket
import stat
import sys
import time

import pytest
from fastapi.testclient import TestClient

from shogai import local_runner, model_choices
from shogai.local_runner import LocalRunner, RunnerError
from shogai.main import create_app
from shogai.model_choices import ModelChoices

from test_model_choices import offline


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_script(tmp_path, monkeypatch):
    """A local-llm.sh that logs what it was given and waits, like a server that is loading."""
    script = tmp_path / "local-llm.sh"
    script.write_text(f"#!/bin/sh\necho \"serve $1 ctx=$SHOGAI_LOCAL_LLM_CTX port=$SHOGAI_LOCAL_LLM_PORT\"\n"
                      f"exec {sys.executable} -c 'import time; time.sleep(60)'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(local_runner.shutil, "which", lambda name: "/usr/local/bin/" + name)
    return script


def runner_for(settings, script, port=None):
    s = settings.with_overrides(local_llm_url=f"http://127.0.0.1:{port or free_port()}/v1",
                                choices=ModelChoices(settings.data_dir / "settings" / "models.json"))
    return LocalRunner(s, script=script), s


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_start_runs_the_script_with_the_size_and_stop_ends_it(settings, fake_script):
    runner, s = runner_for(settings, fake_script)
    runner.start(16384)
    try:
        assert runner.state()["started_here"]
        assert wait_for(lambda: "ctx=16384" in runner.log_tail())
        assert f"port={runner.port}" in runner.log_tail()
        assert s.choices.saved_context() == 16384 and s.local_context == 16384
        assert ModelChoices(s.choices.path).saved_context() == 16384  # remembered across restarts
    finally:
        runner.stop()
    assert runner.proc.poll() is not None and not runner.state()["started_here"]
    assert runner.state()["log_tail"] is None  # stopped on purpose is not a failure


def test_restart_replaces_the_running_process(settings, fake_script):
    runner, _ = runner_for(settings, fake_script)
    runner.start(4096)
    first = runner.proc
    try:
        runner.start(8192)
        assert first.poll() is not None and runner.proc is not first
        assert wait_for(lambda: "ctx=8192" in runner.log_tail())
    finally:
        runner.stop()


def test_only_offered_sizes_are_accepted(settings, fake_script):
    runner, _ = runner_for(settings, fake_script)
    with pytest.raises(RunnerError, match="Unsupported context size"):
        runner.start(12345)
    assert runner.proc is None


def test_another_program_on_the_port_is_never_stopped(settings, fake_script):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        runner, _ = runner_for(settings, fake_script, port=other.getsockname()[1])
        with pytest.raises(RunnerError, match="another program"):
            runner.stop()
        other.getsockname()  # still open: nothing killed this process


def test_reasons_it_cannot_run_here(settings, tmp_path, fake_script, monkeypatch):
    remote = LocalRunner(settings.with_overrides(local_llm_url="http://10.0.0.5:8095/v1"), script=fake_script)
    assert "another machine" in remote.unavailable()
    assert "missing" in LocalRunner(settings, script=tmp_path / "nope.sh").unavailable()
    monkeypatch.setattr(local_runner.shutil, "which", lambda name: None)
    assert "brew install llama.cpp" in LocalRunner(settings, script=fake_script).unavailable()


def test_the_apps_own_llama_server_counts(settings, tmp_path, fake_script, monkeypatch):
    """The macOS app ships llama-server in its bin/ folder: no Homebrew needed."""
    from shogai import config

    monkeypatch.setattr(local_runner.shutil, "which", lambda name: None)
    bundled = tmp_path / "bin" / "llama-server"
    bundled.parent.mkdir()
    bundled.write_text("#!/bin/sh\n")
    bundled.chmod(0o755)
    monkeypatch.setattr(config, "BUNDLED_BIN", bundled.parent)
    assert LocalRunner(settings, script=fake_script).unavailable() is None


def test_in_docker_it_points_to_the_host(settings, fake_script):
    docker = LocalRunner(settings.with_overrides(local_llm_url="http://host.docker.internal:8095/v1"),
                         script=fake_script)
    assert "runs in Docker" in docker.unavailable()
    assert not docker.state()["can_manage"]
    with pytest.raises(RunnerError, match="stop it there"):
        docker.stop()


def test_api_starts_reports_and_stops(settings, fake_script, monkeypatch):
    monkeypatch.setattr(model_choices, "local_status", offline)
    monkeypatch.setattr(local_runner, "SCRIPT", fake_script)
    s = settings.with_overrides(local_llm_url=f"http://127.0.0.1:{free_port()}/v1")
    with TestClient(create_app(settings=s)) as c:
        local = c.get("/api/models").json()["local"]
        assert local["can_manage"] and not local["started_here"]
        assert [o["tokens"] for o in local["options"]] == [4096, 8192, 16384, 32768]
        assert c.post("/api/models/local/start", json={"context": 999}).status_code == 409
        local = c.post("/api/models/local/start", json={"context": 16384}).json()["local"]
        try:
            assert local["started_here"] and local["starting"] and local["saved_context"] == 16384
            assert local["context"] == 16384  # prompts are sized for the new window
        finally:
            local = c.post("/api/models/local/stop").json()["local"]
        assert not local["started_here"] and not local["starting"]


def test_local_status_picks_up_the_running_size(settings):
    import httpx

    from shogai.model_choices import local_status

    s = settings.with_overrides(choices=ModelChoices(settings.data_dir / "m.json"))

    def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-0.8b"}]})
        return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 32768}, "modalities": {}})

    import asyncio

    status = asyncio.run(local_status(s, transport=httpx.MockTransport(handler)))
    assert status["context"] == 32768 and s.local_context == 32768
