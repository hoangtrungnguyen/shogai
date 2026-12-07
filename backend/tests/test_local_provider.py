"""The local model as a provider (SHOGAI_PROVIDER=local): settings, client and routing, with the model faked."""

import json
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from shogai import local_llm
from shogai.advisor import TOOL_DECLARATIONS
from shogai.analyzers import Item, SubjectContext, analyze_image, analyze_text
from shogai.config import LOCAL_JOBS, load_settings
from shogai.local_llm import LocalLLMError, capped_schema, structured, tool_chat
from shogai.main import create_app
from shogai.schemas import ImageAnalysis, ProfileUpdate, SourceAnalysis
from shogai.synthesis import synthesize_profile

from test_api import PNG_1PX, parse_sse

ANALYSIS = {"title": "Coffee chat", "summary": "Talked about coffee.", "about_subject": True,
            "observations": [{"category": "preferences", "statement": "Likes coffee", "evidence": "said so",
                              "certainty": "confirmed"}]}


def local(settings, *jobs):
    """Settings with the given jobs (or all) on the local model."""
    if not jobs:
        return settings.with_overrides(provider="local")
    return settings.with_overrides(provider_overrides=tuple((j, "local") for j in jobs))


def reply(content, finish="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None),
                                                    finish_reason=finish)], usage=None)


def chunk(content=None, calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=calls))],
                           usage=None)


def call_delta(index, *, id_=None, name=None, args=None):
    return SimpleNamespace(index=index, id=id_, function=SimpleNamespace(name=name, arguments=args))


async def stream_of(chunks):
    for c in chunks:
        yield c


class FakeLocal:
    """Stands in for AsyncOpenAI pointed at llama-server: scripted replies, records every request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return stream_of(r) if kwargs.get("stream") else r


def bad_request(message):
    resp = httpx.Response(400, request=httpx.Request("POST", "http://127.0.0.1:8095/v1/chat/completions"))
    return openai.BadRequestError(message, response=resp, body=None)


CTX = SubjectContext(slug="ana", name="Ana", relationship="friend", aliases=[], known="")


async def no_status(_msg):
    pass


# ------------------------------------------------------------------ settings


def test_provider_defaults_to_gemini_and_takes_overrides(settings, monkeypatch):
    assert all(settings.provider_for(job) == "gemini" for job in LOCAL_JOBS)
    monkeypatch.setenv("SHOGAI_PROVIDER", "LOCAL")
    monkeypatch.setenv("SHOGAI_PROVIDER_ADVISOR", "gemini")
    s = load_settings()
    assert s.provider_for("text") == "local" and s.provider_for("advisor") == "gemini"
    assert s.provider_for("video") == "gemini"  # the local model can't watch videos


def test_a_typo_in_the_provider_fails_loudly(monkeypatch):
    monkeypatch.setenv("SHOGAI_PROVIDER_TEXT", "locla")
    with pytest.raises(ValueError, match="SHOGAI_PROVIDER_TEXT"):
        load_settings()


# ------------------------------------------------------------------ client


def test_capped_schema_limits_every_list():
    schema = capped_schema(SourceAnalysis.model_json_schema(), most=7)
    arrays = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "array":
                arrays.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    assert arrays and all(a["maxItems"] == 7 for a in arrays)
    assert "maxItems" not in json.dumps(SourceAnalysis.model_json_schema())  # the original is untouched


async def test_structured_uses_the_grammar_and_validates(settings):
    model = FakeLocal([reply(json.dumps(ANALYSIS))])
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="Analyze.", task="text", client=model)
    assert out.observations[0].statement == "Likes coffee"
    sent = model.calls[0]
    assert sent["temperature"] == 0
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["schema"]["properties"]["observations"]["maxItems"] == 20
    assert "JSON Schema" in sent["messages"][0]["content"]
    assert "SourceAnalysis" not in json.dumps(sent)  # else the model copies the class name into "title"
    assert "title" in sent["response_format"]["json_schema"]["schema"]["properties"]  # the field itself stays


async def test_structured_sends_an_image_and_retries_a_cut_off_answer(settings):
    image = dict(ANALYSIS, image_type="photo_of_person", is_portrait=True)
    model = FakeLocal([reply('{"title": "Pho', finish="length"), reply(json.dumps(image))])
    out = await structured(settings, prompt="photo", schema=ImageAnalysis, system="Look.", task="image",
                           image_url="data:image/png;base64,AAAA", client=model)
    assert out.is_portrait
    assert model.calls[0]["messages"][1]["content"][0]["type"] == "image_url"
    assert len(model.calls) == 2


async def test_structured_gives_up_after_two_cut_off_answers(settings):
    model = FakeLocal([reply("{", finish="length"), reply("{", finish="length")])
    with pytest.raises(LocalLLMError, match="cut off"):
        await structured(settings, prompt="x", schema=SourceAnalysis, system="s", task="text", client=model)


async def test_a_prompt_too_long_for_the_context_says_what_to_do(settings):
    model = FakeLocal([bad_request("exceed_context_size_error: the request exceeds the available context size")])
    with pytest.raises(LocalLLMError, match="SHOGAI_LOCAL_LLM_CTX"):
        await structured(settings, prompt="x" * 10, schema=SourceAnalysis, system="s", task="text", client=model)


async def test_errors_and_usage_are_logged_as_local(settings):
    model = FakeLocal([reply(json.dumps(ANALYSIS))])
    await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    log = settings.usage_log_path.read_text()
    assert ",local," in log and settings.local_model in log


async def test_tool_chat_streams_tools_then_text():
    settings = load_settings()
    model = FakeLocal([
        [chunk(calls=[call_delta(0, id_="c1", name="get_person_profile", args='{"per')]),
         chunk(calls=[call_delta(0, args='son": "Ana"}')])],
        [chunk("Ana loves "), chunk("tea [s1].")],
    ])
    ran = []

    def execute(name, args):
        ran.append((name, args))
        return {"profile": "# Ana\n- Loves tea [s1]"}, [{"type": "extra", "x": 1}]

    events = [e async for e in tool_chat(settings, task="advisor", system="sys", declarations=TOOL_DECLARATIONS,
                                         messages=[{"role": "user", "content": "What does Ana like?"}],
                                         execute=execute, label=lambda n, a: f"Reading {a['person']}", client=model)]
    assert events[0] == {"type": "tool", "name": "get_person_profile", "label": "Reading Ana"}
    assert events[1] == {"type": "extra", "x": 1}
    assert "".join(e["delta"] for e in events if e["type"] == "text") == "Ana loves tea [s1]."
    assert events[-1] == {"type": "done"}
    assert ran == [("get_person_profile", {"person": "Ana"})]
    second = model.calls[1]["messages"]
    assert second[-2]["tool_calls"][0]["function"]["arguments"] == '{"person": "Ana"}'
    assert second[-1] == {"role": "tool", "tool_call_id": "c1", "content": '{"profile": "# Ana\\n- Loves tea [s1]"}'}


async def test_tool_chat_last_round_offers_no_tools():
    settings = load_settings()
    loop = [[chunk(calls=[call_delta(0, id_=f"c{i}", name="list_people", args="{}")])] for i in range(2)]
    model = FakeLocal([*loop, [chunk("Done.")]])
    events = [e async for e in tool_chat(settings, task="advisor", system="s", declarations=TOOL_DECLARATIONS,
                                         messages=[{"role": "user", "content": "hi"}],
                                         execute=lambda n, a: ({"people": []}, []), label=lambda n, a: n,
                                         max_rounds=2, client=model)]
    assert "tools" not in model.calls[2]
    assert events[-2:] == [{"type": "text", "delta": "Done."}, {"type": "done"}]


async def test_tool_chat_needs_a_user_message_last():
    events = [e async for e in tool_chat(load_settings(), task="advisor", system="s", declarations=[],
                                         messages=[{"role": "assistant", "content": "hi"}],
                                         execute=lambda n, a: ({}, []), label=lambda n, a: n, client=FakeLocal([]))]
    assert events == [{"type": "error", "message": "The last message must come from the user."}]


# ------------------------------------------------------------------ routing


class NoGemini:
    """Any use of Gemini fails the test."""

    configured = False

    def __getattr__(self, name):
        raise AssertionError(f"Gemini was used ({name}) for a local job")


async def test_text_note_goes_to_the_local_model(settings, monkeypatch):
    seen = {}

    async def fake_structured(s, **kw):
        seen.update(kw)
        return SourceAnalysis.model_validate(ANALYSIS)

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="text", label="note", text="Ana loves coffee.")
    result = await analyze_text(NoGemini(), local(settings, "text"), CTX, item, no_status)
    assert result.model == settings.local_model
    assert "Ana loves coffee." in seen["prompt"] and seen["task"] == "text"


async def test_long_text_is_cut_to_the_local_context(settings, monkeypatch):
    seen = {}

    async def fake_structured(s, **kw):
        seen.update(kw)
        return SourceAnalysis.model_validate(ANALYSIS)

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="text", label="note", text="word " * 50_000)
    await analyze_text(NoGemini(), local(settings, "text"), CTX, item, no_status)
    assert len(seen["prompt"]) < 20_000 and "truncated to fit the local model" in seen["prompt"]


async def test_a_link_is_fetched_for_the_local_model(settings, monkeypatch):
    async def fake_read(s, url):
        return f"Page: {url}\n\nAna's blog about coffee."

    async def fake_structured(s, **kw):
        assert "Ana's blog about coffee." in kw["prompt"]
        return SourceAnalysis.model_validate(ANALYSIS)

    monkeypatch.setattr(local_llm, "read_url", fake_read)
    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="text", label="blog", url="https://example.com/ana")
    result = await analyze_text(NoGemini(), local(settings, "text"), CTX, item, no_status)
    assert result.web_sources == [{"title": "https://example.com/ana", "uri": "https://example.com/ana"}]


async def test_a_pdf_still_goes_to_gemini(settings, tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    class Gem:
        async def file_part(self, path, mime, status):
            raise RuntimeError("gemini used")

    item = Item(id="i1", kind="text", label="paper.pdf", path=pdf, mime_type="application/pdf")
    with pytest.raises(RuntimeError, match="gemini used"):
        await analyze_text(Gem(), local(settings, "text"), CTX, item, no_status)


async def test_photo_goes_to_the_local_model_with_the_image(settings, monkeypatch, tmp_path):
    photo = tmp_path / "ana.png"
    photo.write_bytes(PNG_1PX)
    seen = {}

    async def fake_structured(s, **kw):
        seen.update(kw)
        return ImageAnalysis.model_validate(dict(ANALYSIS, image_type="photo_of_person", is_portrait=True))

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="image", label="ana.png", path=photo, mime_type="image/png", original="ana.png")
    result = await analyze_image(NoGemini(), local(settings, "image"), CTX, item, no_status)
    assert seen["image_url"].startswith("data:image/png;base64,") and seen["schema"] is ImageAnalysis
    assert result.model == settings.local_model and result.is_portrait


async def test_profile_merge_goes_to_the_local_model(settings, store, monkeypatch):
    person = store.create("Ana")
    update = ProfileUpdate(summary="Coffee lover.", profile_markdown="# Ana\n\n- Likes coffee [s1]")

    async def fake_structured(s, **kw):
        assert kw["schema"] is ProfileUpdate and kw["task"] == "synthesize"
        return update

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    assert await synthesize_profile(NoGemini(), local(settings, "synthesize"), person, []) is update


def test_chat_runs_locally_without_a_gemini_key(settings, monkeypatch):
    model = FakeLocal([[chunk("Hello from the local model.")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    s = local(settings).with_overrides(gemini_api_key=None, local_web="off")
    with TestClient(create_app(settings=s)) as c:
        health = c.get("/api/health").json()
        assert health["providers"]["advisor"] == "local" and health["models"]["advisor"] == s.local_model
        events = parse_sse(c.post("/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]}).text)
    assert events == [{"type": "text", "delta": "Hello from the local model."}, {"type": "done"}]
    assert model.calls[0]["tools"][0]["function"]["name"] == "list_people"  # the app's tools, in OpenAI format


def test_gemini_jobs_still_need_the_key(settings):
    s = local(settings, "advisor").with_overrides(gemini_api_key=None)
    with TestClient(create_app(settings=s)) as c:
        c.post("/api/people", json={"name": "Ana"})
        assert c.post("/api/people/ana/rebuild").status_code == 503  # profile merging is still Gemini's
