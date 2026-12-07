"""The Models page: switching jobs between Gemini and the local model at run time, saved across restarts."""

import json

import httpx
from fastapi.testclient import TestClient

from shogai import model_choices
from shogai.config import LOCAL_JOBS
from shogai.main import create_app
from shogai.model_choices import ModelChoices, local_status


async def offline(settings, transport=None):
    return {"url": settings.local_llm_url, "name": settings.local_model, "reachable": False, "model": None,
            "vision": None, "context": settings.local_context, "error": "Not running."}


def jobs(body):
    return {j["job"]: j for j in body["jobs"]}


def test_saved_choice_wins_over_env_and_clears_back(settings, tmp_path):
    choices = ModelChoices(tmp_path / "models.json")
    s = settings.with_overrides(provider="local", provider_overrides=(("advisor", "gemini"),), choices=choices)
    assert s.provider_for("advisor") == "gemini" and s.provider_for("text") == "local"
    choices.update({"advisor": "local", "text": "gemini"})
    assert s.provider_for("advisor") == "local" and s.provider_for("text") == "gemini"
    assert s.with_overrides(port=1).provider_for("advisor") == "local"  # copies share the choices
    assert ModelChoices(tmp_path / "models.json").saved() == {"advisor": "local", "text": "gemini"}  # restart
    choices.update({"advisor": None})
    assert s.provider_for("advisor") == "gemini"  # back to SHOGAI_PROVIDER_ADVISOR
    assert s.provider_for("video") == "gemini"  # never local


def test_a_broken_file_is_ignored(tmp_path):
    path = tmp_path / "models.json"
    path.write_text('{"providers": {"text": "local", "image": "cloud", "video": "local"}}')
    assert ModelChoices(path).saved() == {"text": "local"}
    path.write_text("not json")
    assert ModelChoices(path).saved() == {}


def test_models_api_switches_jobs_at_once(settings, monkeypatch):
    monkeypatch.setattr(model_choices, "local_status", offline)
    with TestClient(create_app(settings=settings)) as c:
        body = c.get("/api/models").json()
        assert [j["job"] for j in body["jobs"]] == list(LOCAL_JOBS)
        assert all(j["provider"] == "gemini" and not j["saved"] and j["cloud_ready"] for j in body["jobs"])
        assert body["gemini"]["configured"] and "Videos" in body["always_gemini"]

        body = c.put("/api/models", json={"providers": {"advisor": "local", "image": "local"}}).json()
        assert jobs(body)["advisor"] == {**jobs(body)["advisor"], "provider": "local", "saved": True,
                                         "default": "gemini", "model": settings.local_model}
        assert c.get("/api/health").json()["providers"]["advisor"] == "local"
        saved = json.loads((settings.data_dir / "settings" / "models.json").read_text())
        assert saved == {"providers": {"advisor": "local", "image": "local"}}

        assert c.put("/api/models", json={"providers": {"video": "local"}}).status_code == 422
        assert c.put("/api/models", json={"providers": {"text": "cloud"}}).status_code == 422

        body = c.delete("/api/models").json()
        assert all(j["provider"] == "gemini" and not j["saved"] for j in body["jobs"])


def test_a_local_switch_lets_chat_run_without_a_gemini_key(settings, monkeypatch):
    monkeypatch.setattr(model_choices, "local_status", offline)
    s = settings.with_overrides(gemini_api_key=None, local_llm_url="http://127.0.0.1:9/v1")  # nothing listens there
    with TestClient(create_app(settings=s)) as c:
        assert c.post("/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]}).status_code == 503
        c.put("/api/models", json={"providers": {"advisor": "local"}})
        resp = c.post("/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]})
        assert resp.status_code == 200
        assert "./scripts/local-llm.sh" in resp.text  # the local model's own error, as a chat event


async def test_local_status_reads_the_model_and_vision(settings):
    def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "visionpsy2-850m"}]})
        return httpx.Response(200, json={"modalities": {"vision": True}})

    status = await local_status(settings, transport=httpx.MockTransport(handler))
    assert status["reachable"] and status["model"] == "visionpsy2-850m" and status["vision"] is True

    def down(request):
        raise httpx.ConnectError("refused")

    status = await local_status(settings, transport=httpx.MockTransport(down))
    assert not status["reachable"] and "./scripts/local-llm.sh" in status["error"]
