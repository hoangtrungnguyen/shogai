"""Image analysis through the OpenAI-compatible vision model (faked, offline)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from shogai import vision
from shogai.analyzers import analyze_image
from shogai.analyzers.base import Item, SubjectContext
from shogai.gemini import GeminiError

GOOD = {
    "title": "Beach day",
    "summary": "Mai at the beach with friends.",
    "about_subject": True,
    "observations": [
        {
            "category": "interests",
            "statement": "Mai enjoys swimming.",
            "evidence": "Photo shows her in the sea.",
            "certainty": "likely",
        }
    ],
    "image_type": "photo_of_person",
    "is_portrait": True,
    "visible_text": None,
}


def _resp(text: str | None):
    msg = SimpleNamespace(content=text)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])


class FakeCompletions:
    def __init__(self, replies, reject_formats=()):
        self.replies = list(replies)
        self.reject_formats = set(reject_formats)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        fmt = (kwargs.get("response_format") or {}).get("type")
        if fmt in self.reject_formats:
            req = httpx.Request("POST", "https://x/v1/chat/completions")
            raise openai.BadRequestError(
                "unsupported response_format", response=httpx.Response(400, request=req), body=None
            )
        return _resp(self.replies.pop(0))


@pytest.fixture
def vision_settings(settings):
    return settings.with_overrides(vision_api_key="k", model_vision="qwen/qwen3.8-flash")


@pytest.fixture
def image_item(tmp_path):
    path = tmp_path / "beach.jpg"
    path.write_bytes(b"\xff\xd8\xff fake jpeg")
    return Item(id="i1", kind="image", label="beach.jpg", path=path, mime_type="image/jpeg", original="beach.jpg")


@pytest.fixture
def ctx():
    return SubjectContext(slug="mai", name="Mai", relationship="friend", aliases=[], known="")


def _install(monkeypatch, completions):
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(vision, "_client", lambda settings: client)


async def _noop(_msg: str) -> None:
    pass


class ExplodingGemini:
    def __getattr__(self, name):
        raise AssertionError(f"Gemini must not be used for images when a vision key is set ({name})")


async def test_image_uses_vision_model(monkeypatch, vision_settings, image_item, ctx):
    fake = FakeCompletions([json.dumps(GOOD)])
    _install(monkeypatch, fake)

    result = await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)

    assert result.model == "qwen/qwen3.8-flash"
    assert result.is_portrait
    assert result.analysis.title == "Beach day"
    call = fake.calls[0]
    assert call["model"] == "qwen/qwen3.8-flash"
    parts = call["messages"][1]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "Mai" in parts[1]["text"]


async def test_falls_back_to_simpler_response_format(monkeypatch, vision_settings, image_item, ctx):
    fake = FakeCompletions(["```json\n" + json.dumps(GOOD) + "\n```"], reject_formats={"json_schema", "json_object"})
    _install(monkeypatch, fake)

    result = await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)

    assert result.analysis.image_type == "photo_of_person"
    assert [(c.get("response_format") or {}).get("type") for c in fake.calls] == ["json_schema", "json_object", None]


async def test_repairs_malformed_json_once(monkeypatch, vision_settings, image_item, ctx):
    fake = FakeCompletions(['{"title": "oops"}', json.dumps(GOOD)])
    _install(monkeypatch, fake)

    result = await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)

    assert result.analysis.title == "Beach day"
    assert fake.calls[1]["messages"][-1]["role"] == "user"
    assert "did not match" in fake.calls[1]["messages"][-1]["content"]


async def test_gives_up_after_second_bad_json(monkeypatch, vision_settings, image_item, ctx):
    _install(monkeypatch, FakeCompletions(["nope", "still nope"]))

    with pytest.raises(GeminiError, match="malformed JSON"):
        await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)


async def test_a_rejected_key_says_where_to_fix_it(monkeypatch, vision_settings, image_item, ctx):
    class Rejecting(FakeCompletions):
        async def create(self, **kwargs):
            req = httpx.Request("POST", "https://x/v1/chat/completions")
            raise openai.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None)

    _install(monkeypatch, Rejecting([]))
    with pytest.raises(GeminiError, match="rejected the key.*SHOGAI_VISION_API_KEY"):
        await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)
    assert ",vision,qwen/qwen3.8-flash,image," in vision_settings.usage_log_path.read_text()


async def test_vision_answers_wrapped_in_prose_are_repaired(monkeypatch, vision_settings, image_item, ctx):
    fake = FakeCompletions(["Sure, here is the analysis:\n" + json.dumps(GOOD) + "\nLet me know!"])
    _install(monkeypatch, fake)

    result = await analyze_image(ExplodingGemini(), vision_settings, ctx, image_item, _noop)

    assert result.analysis.title == "Beach day" and len(fake.calls) == 1
    assert "max_tokens" not in fake.calls[0] and "temperature" not in fake.calls[0]  # left to the hosted model


async def test_without_vision_key_uses_gemini(monkeypatch, settings, image_item, ctx):
    from shogai.schemas import ImageAnalysis

    class FakeGemini:
        async def file_part(self, path, mime, status):
            return "part", None

        async def generate_structured(self, **kw):
            return ImageAnalysis.model_validate(GOOD), None

        async def delete_file(self, name):
            pass

    monkeypatch.setattr(vision, "_client", lambda s: pytest.fail("vision client used without a key"))
    result = await analyze_image(FakeGemini(), settings.with_overrides(vision_api_key=None), ctx, image_item, _noop)

    assert result.model == settings.model_analyze
