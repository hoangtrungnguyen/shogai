"""The local model as a provider (SHOGAI_PROVIDER=local): settings, client and routing, with the model faked."""

import asyncio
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
from shogai.ingest import IngestPipeline, IngestRequest
from shogai.jobs import Job
from shogai.local_llm import LocalLLMError, capped_schema, structured, tool_chat
from shogai.main import create_app
from shogai.schemas import ImageAnalysis, SourceAnalysis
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


def pieces(response, size=7):
    """A whole reply the way llama-server streams it: piece by piece, then why it ended, then the token counts."""
    choice = response.choices[0]
    text = choice.message.content or ""
    for i in range(0, len(text), size):
        yield chunk(text[i:i + size])
    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=None),
                                                   finish_reason=choice.finish_reason)], usage=None)
    yield SimpleNamespace(choices=[], usage=response.usage)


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
        if not kwargs.get("stream"):
            return r
        return stream_of(pieces(r) if hasattr(r, "choices") else r)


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
    with pytest.raises(LocalLLMError, match="ran out of room.*8,192-token"):
        await structured(settings, prompt="x", schema=SourceAnalysis, system="s", task="text", client=model)
    # Temperature 0 gives the same answer to the same question: the second try has some chance in it.
    assert [c["temperature"] for c in model.calls] == [0, 0.6]


async def test_an_answer_may_use_what_the_session_has_left(settings):
    done = reply(json.dumps(ANALYSIS))
    done.usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=2500, total_tokens=3500)
    model = FakeLocal([done, done, done])
    ask = dict(prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    with local_llm.session():
        await structured(settings, **ask)
        await structured(settings, **ask)
    await structured(settings, **ask)
    assert [c["max_tokens"] for c in model.calls] == [400_000, 397_500, 400_000]


async def test_a_session_ends_at_its_limit(settings):
    done = reply(json.dumps(ANALYSIS))
    done.usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=300, total_tokens=1300)
    model = FakeLocal([done, done])
    ask = dict(prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    with local_llm.session(limit=300):
        await structured(settings, **ask)
        with pytest.raises(LocalLLMError, match="has written 300 tokens, the most for one session"):
            await structured(settings, **ask)
    assert len(model.calls) == 1  # the model wasn't asked again


async def test_notes_read_at_the_same_time_share_one_session(settings):
    done = reply(json.dumps(ANALYSIS))
    done.usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100, total_tokens=1100)
    model = FakeLocal([done] * 3)
    ask = dict(prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    with local_llm.session() as session:
        await asyncio.gather(*(structured(settings, **ask) for _ in range(3)))
    assert session.written == 300


async def test_a_model_that_repeats_itself_is_stopped(settings):
    stuck = '{"title": "Coffee", "summary": "' + "Added photo details bullet (2024-06). " * 500
    model = FakeLocal([reply(stuck, finish="length"), reply(json.dumps(ANALYSIS))])
    seen = []

    async def watched(chunks):
        for c in chunks:
            seen.append(c)
            yield c

    async def counting(**kwargs):
        model.calls.append(kwargs)
        return watched(pieces(model.replies.pop(0)))

    model.chat.completions.create = counting
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)
    assert out.title == "Coffee chat" and len(model.calls) == 2
    assert sum(len(c.choices[0].delta.content or "") for c in seen if c.choices) < 1500  # of some 19,000 characters
    assert settings.usage_log_path.read_text().count(",local,") == 2


async def test_an_observation_that_repeats_costs_none_of_the_others(settings):
    """Qwen3.5-0.8B on a real note: the last observation again and again, sharing its ending with the one before."""
    def item(statement, category):
        return json.dumps({"category": category, "statement": statement, "evidence": "The note states: 'Likes milk tea.'",
                           "certainty": "confirmed", "when": "2024-06"}) + ", "

    stuck = ('{"title": "Team", "summary": "A colleague.", "about_subject": true, "observations": ['
             + item("Likes milk tea.", "preferences") + item("A good colleague.", "relationship_with_user") * 15)
    out = await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text",
                           client=FakeLocal([reply(stuck, finish="length")]))
    assert list(dict.fromkeys(o.statement for o in out.observations)) == ["Likes milk tea.", "A good colleague."]


async def test_a_model_stuck_twice_says_so(settings):
    stuck = '{"title": "' + "- What is their favourite book? - What is their favourite song? " * 100
    model = FakeLocal([reply(stuck), reply(stuck)])
    with pytest.raises(LocalLLMError, match="stuck repeating itself"):
        await structured(settings, prompt="note", schema=SourceAnalysis, system="s", task="text", client=model)


@pytest.mark.parametrize("passage", [
    "- Added photo details bullet (2024-06)\n",
    " ",
    "- **What is their favourite color?**\n- **What is their favourite hobby?**\n- **And their favourite book?**\n",
])
def test_loop_cut_keeps_the_first_copy_of_what_repeats(passage):
    before = '{"summary": "A colleague who joined at the same time.", "profile": "# Ana'
    at = local_llm.loop_cut(before + passage * (300 // len(passage) + 4))
    assert at is not None and len(before + passage) <= at < len(before + passage * 2)


def test_loop_cut_sees_through_counting():
    text = "".join(f"- **2024-{i:02d}** — Works at the company\n" for i in range(1, 41))
    assert local_llm.loop_cut(text) is not None


def test_loop_cut_leaves_a_healthy_answer_alone():
    said = ["Likes milk tea", "Joined in June", "Works in the design team", "Is afraid of dogs", "Plays the piano",
            "Has two sisters", "Prefers voice memos", "Runs on Sundays", "Is learning Japanese", "Grew up in Huế",
            "Hates phone calls", "Collects stamps"]
    answer = json.dumps(dict(ANALYSIS, observations=[
        {"category": "preferences", "statement": s, "evidence": "The note says so.", "certainty": "confirmed",
         "when": None, "sensitive": False} for s in said]), indent=2)
    assert all(local_llm.loop_cut(answer[:n]) is None for n in range(0, len(answer), 20))
    assert local_llm.loop_cut("| 08:00 | 12 |\n| 09:00 | 15 |\n| 10:00 | 11 |\n") is None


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


async def test_a_short_note_the_model_calls_unrelated_is_kept(settings, monkeypatch):
    """What small models do to "Joined the company when I did": no name in it, so "not about them"; and they copy the
    date from the example in the instructions."""
    said = {"category": "work_education", "statement": "Joined the company when the user did.", "evidence": "x",
            "certainty": "confirmed", "when": "2024-06"}
    analysis = dict(ANALYSIS, about_subject=False, observations=[
        said, dict(said, statement="joined the company when the user did"),
        dict(said, statement="The user is building a profile of Ana."),
        dict(said, statement="Moved teams.", when="(present)"), dict(said, statement="Got promoted.", when="2023")])

    async def fake_structured(s, **kw):
        return SourceAnalysis.model_validate(analysis)

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    item = Item(id="i1", kind="text", label="Personal thoughts", text="Joined when I did, promoted in 3/2023.")
    out = await analyze_text(NoGemini(), local(settings, "text"), CTX, item, no_status)
    assert out.analysis.about_subject and "does not appear to concern" not in out.markdown
    assert [(o.statement, o.when) for o in out.analysis.observations] == [
        ("Joined the company when the user did.", None), ("Moved teams.", None), ("Got promoted.", "2023")]


async def test_the_local_model_is_not_shown_what_is_already_known(settings, monkeypatch, tmp_path):
    """It repeats that as if the new source said it: a photo of milk tea "confirmed" that she was at work."""
    prompts = []

    async def fake_structured(s, **kw):
        prompts.append(kw["prompt"])
        return kw["schema"].model_validate(dict(ANALYSIS, image_type="other", is_portrait=False))

    monkeypatch.setattr(local_llm, "structured", fake_structured)
    ctx = SubjectContext(slug="ana", name="Ana", relationship="friend", aliases=["Annie"], known="- Is at work [s1]")
    photo = tmp_path / "tea.png"
    photo.write_bytes(PNG_1PX)
    await analyze_text(NoGemini(), local(settings, "text"), ctx, Item(id="a", kind="text", label="n", text="Tea."),
                       no_status)
    await analyze_image(NoGemini(), local(settings, "image"), ctx,
                        Item(id="b", kind="image", label="tea.png", path=photo, mime_type="image/png"), no_status)
    assert all("Is at work" not in p and "Ana (relationship to the user: friend); also known as Annie" in p
               for p in prompts) and len(prompts) == 2
    assert "Is at work" in ctx.render()  # Gemini still gets it


async def test_profile_merge_on_local_needs_no_model(settings, store, monkeypatch):
    async def no_model(*args, **kw):
        raise AssertionError("merging must not ask the local model")

    monkeypatch.setattr(local_llm, "structured", no_model)
    person = store.create("Ana")
    note = ("# Coffee\n\n**Summary.** Ana likes coffee.\n\n## Observations\n\n"
            "- **Preferences** · confirmed — Likes coffee  \n  _Evidence:_ said so\n")
    record = store.add_source("ana", kind="text", title="Coffee", summary="Ana likes coffee.", markdown=note)
    update = await synthesize_profile(NoGemini(), local(settings, "synthesize"), person, [(record, note)])
    assert "## Likes & Dislikes\n\n- Likes coffee [s1]" in update.profile_markdown


async def test_one_consume_is_one_session_and_ends_in_a_profile(settings, store, monkeypatch):
    done = reply(json.dumps(ANALYSIS))
    done.usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100, total_tokens=1100)
    model = FakeLocal([done] * 4)
    monkeypatch.setattr(local_llm, "client_for", lambda endpoint: model)
    s = local(settings)
    monkeypatch.setattr("shogai.ingest.MAX_PARALLEL", 1)
    store.create("Ana")

    async def consume(*labels):
        job = Job("ingest", "ana", "Ana", "notes")
        items = [Item(id=x, kind="text", label=x, text=f"Note {x}") for x in labels]
        await IngestPipeline(store, NoGemini(), s).run(job, IngestRequest("ana", items))
        assert job.status == "done", job.error

    await consume("a", "b", "c")
    await consume("d")
    assert [c["max_tokens"] for c in model.calls] == [400_000, 399_900, 399_800, 400_000]
    assert "- Likes coffee [s1, s2, s3, s4]" in store.get("ana").body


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
