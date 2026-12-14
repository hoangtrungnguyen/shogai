"""The local model as a provider (SHOGAI_PROVIDER=local): settings, client and routing, with the model faked."""

import json
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from shogai import local_llm
from shogai.advisor import TOOL_DECLARATIONS, Advisor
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


def bad_request(message, body=None):
    resp = httpx.Response(400, request=httpx.Request("POST", "http://127.0.0.1:8095/v1/chat/completions"))
    return openai.BadRequestError(message, response=resp, body=body)


def overflow(n_prompt=10676):
    """What llama-server really sends: the error type is in the body; the message only says what happened."""
    message = f"request ({n_prompt} tokens) exceeds the available context size (8192 tokens), try increasing it"
    return bad_request(f"Error code: 400 - {message}", body={"code": 400, "message": message,
                                                              "type": "exceed_context_size_error",
                                                              "n_prompt_tokens": n_prompt, "n_ctx": 8192})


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
    model = FakeLocal([overflow()])
    with pytest.raises(LocalLLMError, match="SHOGAI_LOCAL_LLM_CTX"):
        await structured(settings, prompt="x" * 10, schema=SourceAnalysis, system="s", task="text", client=model)


async def test_errors_and_usage_are_logged_as_local(settings):
    model = FakeLocal([reply(json.dumps(ANALYSIS))])
    await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    log = settings.usage_log_path.read_text()
    assert ",local," in log and settings.local_model in log


@pytest.mark.parametrize("raw, expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": [1, 2]}\n```', {"a": [1, 2]}),
    ('Sure! Here it is:\n{"a": "x"}\nHope that helps {really}.', {"a": "x"}),
    ('{"a": [1, 2,], "b": {"c": true,},}', {"a": [1, 2], "b": {"c": True}}),
    ('{"a": "line one\nline\ttwo"}', {"a": "line one\nline\ttwo"}),
    ('{"a": "say \\"hi\\" {not a brace}"}', {"a": 'say "hi" {not a brace}'}),
    # cut off: back to the last complete item, then closed
    ('{"title": "T", "obs": [{"s": "one"}, {"s": "tw', {"title": "T", "obs": [{"s": "one"}]}),
    ('{"title": "T", "n": 12, "flag": tr', {"title": "T", "n": 12}),
    ('{"title": "T", "obs": [', {"title": "T", "obs": []}),
    ('{"title": "T", "obs": [{"s": "one", "t": "x"', {"title": "T", "obs": []}),
    ('[{"a": 1}, {"b": [1, 2', [{"a": 1}]),
    ('{"title": "Pho', {}),
])
def test_repair_json(raw, expected):
    assert json.loads(local_llm.repair_json(raw)) == expected


def test_repair_json_leaves_text_without_json_alone():
    assert local_llm.repair_json("  nope  ") == "nope"


async def test_structured_repairs_prose_and_fences_without_asking_again(settings):
    model = FakeLocal([reply("Here you go:\n```json\n" + json.dumps(ANALYSIS) + "\n```\nDone.")])
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    assert out.title == "Coffee chat" and len(model.calls) == 1


async def test_structured_keeps_the_finished_items_of_a_cut_off_answer(settings):
    second = {"category": "habits", "statement": "Drinks tea at ni", "evidence": "said so", "certainty": "likely"}
    raw = json.dumps(dict(ANALYSIS, observations=[*ANALYSIS["observations"], second]))
    cut = raw[:raw.index("at ni") + 5]
    model = FakeLocal([reply(cut, finish="length")])
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    assert [o.statement for o in out.observations] == ["Likes coffee"]  # the half-written one is dropped
    assert len(model.calls) == 1


async def test_structured_sends_a_wrong_answer_back_with_the_error(settings):
    model = FakeLocal([reply('{"title": "only a title"}'), reply(json.dumps(ANALYSIS))])
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    assert out.title == "Coffee chat"
    retry = model.calls[1]["messages"]
    assert retry[-2] == {"role": "assistant", "content": '{"title": "only a title"}'}
    assert retry[-1]["role"] == "user" and "did not match the schema" in retry[-1]["content"]


async def test_text_takes_a_conversation(settings):
    model = FakeLocal([reply("  Hi Ana!  ")])
    out = await local_llm.text(settings, system="Be kind.", task="public_reply", client=model,
                               messages=[{"role": "user", "content": "Hello"}])
    assert out == "Hi Ana!"
    assert model.calls[0]["messages"] == [{"role": "system", "content": "Be kind."},
                                          {"role": "user", "content": "Hello"}]


async def test_text_wants_prompt_or_messages(settings):
    with pytest.raises(ValueError):
        await local_llm.text(settings, system="s", task="t", client=FakeLocal([]))


async def test_stream_text_yields_pieces_and_logs_usage(settings):
    end = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=9, completion_tokens=2, total_tokens=11,
                                                            completion_tokens_details=None))
    model = FakeLocal([[chunk("Hel"), chunk("lo"), end]])
    pieces = [p async for p in local_llm.stream_text(settings, prompt="hi", system="s", task="draft", client=model)]
    assert pieces == ["Hel", "lo"]
    assert model.calls[0]["stream"] is True and model.calls[0]["stream_options"] == {"include_usage": True}
    rows = settings.usage_log_path.read_text().splitlines()
    assert len(rows) == 2 and ",local," in rows[1] and ",draft,9,2," in rows[1] and rows[1].count(",ok,") == 1


async def test_stream_text_turns_a_broken_stream_into_a_clear_error(settings):
    async def broken():
        yield chunk("Hel")
        raise openai.APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:8095/v1/chat/completions"))

    class Model(FakeLocal):
        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return broken()

    pieces = []
    with pytest.raises(LocalLLMError, match="local-llm.sh"):
        async for p in local_llm.stream_text(settings, prompt="hi", system="s", task="draft", client=Model([])):
            pieces.append(p)
    assert pieces == ["Hel"]
    assert ",error," in settings.usage_log_path.read_text()


def test_the_app_points_to_the_models_page_when_the_local_model_is_not_there(settings):
    exc = openai.APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:8095/v1/chat/completions"))
    endpoint = local_llm.local_endpoint(settings)
    assert "./scripts/local-llm.sh" in local_llm._describe(endpoint, settings, exc)
    in_app = local_llm._describe(endpoint, settings.with_overrides(desktop=True), exc)
    assert "Models page" in in_app and "local-llm.sh" not in in_app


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
    assert result.model == settings.local_model
    assert not result.is_portrait  # it calls a bowl of ramen a portrait: never the profile picture


async def test_local_photo_answers_are_fixed_before_the_note(settings, monkeypatch, tmp_path):
    photo = tmp_path / "ana.png"
    photo.write_bytes(PNG_1PX)
    answers = [dict(ANALYSIS, image_type="photo_of_person", is_portrait=False, about_subject=False,
                    visible_text="NONE"),
               dict(ANALYSIS, image_type="other", is_portrait=False, about_subject=False, observations=[])]

    async def fake_structured(s, **kw):
        return ImageAnalysis.model_validate(answers.pop(0))

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="image", label="ana.png", path=photo, mime_type="image/png", original="ana.png")
    described = await analyze_image(NoGemini(), local(settings, "image"), CTX, item, no_status)
    assert described.analysis.about_subject and "does not appear to concern" not in described.markdown
    assert described.analysis.visible_text is None and "Visible text" not in described.markdown
    empty = await analyze_image(NoGemini(), local(settings, "image"), CTX, item, no_status)
    assert not empty.analysis.about_subject and "does not appear to concern" in empty.markdown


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


async def test_a_streaming_chat_too_long_for_the_context_says_what_to_do():
    events = tool_chat(load_settings(), task="advisor", system="s", declarations=TOOL_DECLARATIONS,
                       messages=[{"role": "user", "content": "hi"}], execute=lambda n, a: ({}, []),
                       label=lambda n, a: n, client=FakeLocal([overflow()]))
    with pytest.raises(LocalLLMError, match="SHOGAI_LOCAL_LLM_CTX"):
        [e async for e in events]


def test_local_advisor_prompt_fits_the_context_with_many_people(settings, store):
    s = settings.with_overrides(local_ctx=2048)  # small, so a modest circle overflows it
    for i in range(120):
        store.create(f"Person {i:03d}", relationship="friend from university",
                     aliases=[f"P{i}"]).slug
    store.update_properties("person-119", {"priority": 1})
    store.update_properties("person-118", {"follow_up": True})
    advisor = Advisor(store, gem=None, settings=s)
    full = advisor.system_prompt([])
    local = advisor.system_prompt([], local=True)
    assert "Person 050" in full and len(local) < len(full)
    assert len(local) <= 2048 * 0.55 * 2.8
    # highest priority first, then follow-ups; the rest are pointed to the tools
    lines = [ln for ln in local.splitlines() if ln.startswith("- Person")]
    assert lines[0].startswith("- Person 119 (id: person-119) — friend from university (aka P119) [priority 1]")
    assert lines[1].startswith("- Person 118") and lines[1].endswith("[follow up]")
    assert f"…and {120 - len(lines)} more" in local and "list_people or search_notes" in local
    assert "PEOPLE IN THE KNOWLEDGE BASE (120)" in local


def test_local_advisor_prompt_keeps_focused_profiles_whole(settings, store):
    for i in range(60):
        store.create(f"Person {i:03d}", relationship="friend")
    ana = store.create("Ana")
    store.save_profile(ana.slug, body="# Ana\n\n- Loves Hội An lanterns [s1]")
    advisor = Advisor(store, gem=None, settings=settings.with_overrides(local_ctx=2048))
    without, with_focus = advisor.system_prompt([], local=True), advisor.system_prompt(["ana"], local=True)
    assert "Loves Hội An lanterns" in with_focus
    count = lambda text: sum(ln.startswith("- Person") for ln in text.splitlines())  # noqa: E731
    assert count(with_focus) < count(without)  # the profile takes its room from the index


def test_gemini_advisor_prompt_is_unchanged(settings, store):
    store.create("Ana", relationship="friend")
    assert "more, left out" not in Advisor(store, gem=None, settings=settings).system_prompt([])


def test_local_profile_drops_the_source_log_keeps_references_and_cuts():
    from shogai.advisor import local_profile

    raw = ("---\nname: Ana\n---\n# Ana\n\n- Loves tea [s1]\n\n## References\n- [[Bảo]]\n\n"
           "## Source Log\n\n- **[s1]** 2026-12-07 · text")
    out = local_profile(raw, cap=10_000)
    assert "Loves tea" in out and "[[Bảo]]" in out and "Source Log" not in out
    cut = local_profile(raw + "\n" + "x" * 5000, cap=40)
    assert len(cut) < 120 and cut.endswith("cut to fit the local model)")
