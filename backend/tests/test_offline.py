"""Offline mode (SHOGAI_OFFLINE=1): every cloud call fails with one clear message; the local model still works."""

import pytest
from fastapi.testclient import TestClient

from shogai import local_llm, model_choices, vision
from shogai.config import load_settings
from shogai.gemini import GeminiError, GeminiService
from shogai.local_llm import LocalLLMError
from shogai.main import create_app
from shogai.schemas import ImageAnalysis

from test_local_provider import FakeLocal, chunk, local
from test_model_choices import offline as local_not_running
from test_api import parse_sse


@pytest.fixture
def off(settings):
    return settings.with_overrides(offline=True)


def test_offline_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("SHOGAI_OFFLINE", "1")
    assert load_settings().offline
    monkeypatch.setenv("SHOGAI_OFFLINE", "")
    assert not load_settings().offline


def test_gemini_is_blocked_even_with_a_key(off):
    with pytest.raises(GeminiError, match="Offline mode is on"):
        GeminiService(off).client  # noqa: B018 - the property is the guard


async def test_the_vision_api_is_blocked(off, monkeypatch):
    monkeypatch.setattr(vision, "_client", lambda s: pytest.fail("no client may be made offline"))
    s = off.with_overrides(vision_api_key="vision-key")
    with pytest.raises(GeminiError, match="nothing is sent to the vision model"):
        await vision.analyze_structured(s, image_url="data:image/png;base64,AA==", prompt="p", system="s",
                                        schema=ImageAnalysis)


async def test_the_local_model_gets_no_internet(off):
    assert local_llm.web_tools_for(off) is None
    with pytest.raises(LocalLLMError, match="Offline mode is on"):
        await local_llm.read_url(off, "https://example.com")


def test_cloud_jobs_answer_503_and_local_jobs_still_run(off, monkeypatch):
    model = FakeLocal([[chunk("Hi from the local model.")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(model_choices, "local_status", local_not_running)
    s = local(off, "advisor")
    with TestClient(create_app(settings=s)) as c:
        assert c.get("/api/health").json()["offline"] is True
        body = c.get("/api/models").json()
        assert body["offline"] is True
        assert not any(j["cloud_ready"] for j in body["jobs"])

        c.post("/api/people", json={"name": "Ana"})
        resp = c.post("/api/people/ana/rebuild")  # profile merging is on Gemini here
        assert resp.status_code == 503 and "Offline mode is on" in resp.json()["detail"]

        events = parse_sse(c.post("/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]}).text)
    assert events == [{"type": "text", "delta": "Hi from the local model."}, {"type": "done"}]
    assert all(t["function"]["name"] not in ("web_search", "open_url") for t in model.calls[0]["tools"])
