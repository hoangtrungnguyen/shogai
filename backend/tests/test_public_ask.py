"""Visitors' questions to the AI on the public page (SHOGAI_PUBLIC_ASK): what it may read, and its daily limits."""

import asyncio
import json
import socket
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from shogai import local_llm, public_ask
from shogai.gemini import GeminiError
from shogai.main import create_app
from shogai.public import PublicFolder, PublicServer, create_public_app
from shogai.public_ask import MAX_NOTES, MAX_OUTPUT, MAX_QUESTION, AskError, PublicAsk, estimate_tokens, pick_notes

ANSWER = ["They like ", "tea."]


class FakeGem:
    """Streams an answer as Gemini does: the token counts come with the last chunk."""

    configured = True

    def __init__(self, pieces=ANSWER, tokens=900, error=None, fail_after=None):
        self.pieces, self.tokens, self.error, self.fail_after = pieces, tokens, error, fail_after
        self.calls, self.closed = [], 0

    async def stream(self, *, model, contents, config, thinking=None, task=""):
        self.calls.append({"question": contents, "system": config.system_instruction,
                           "max": config.max_output_tokens, "task": task})
        if self.error:
            raise self.error
        return self._chunks(config.max_output_tokens)

    async def _chunks(self, most):
        try:
            for i, piece in enumerate(self.pieces):
                if i == self.fail_after:
                    raise RuntimeError("the connection to Gemini broke")
                await asyncio.sleep(0)
                yield SimpleNamespace(text=piece, usage_metadata=None)
            tokens = self.tokens(most) if callable(self.tokens) else self.tokens
            yield SimpleNamespace(text=None, usage_metadata=SimpleNamespace(total_token_count=tokens))
        finally:
            self.closed += 1


@pytest.fixture
def on(settings):
    write(settings, "about.md", "---\nname: Trung\nheadline: Builds things\n---\n\n# About me\n\nI like tea.\n")
    return settings.with_overrides(public_ask=True)


@pytest.fixture
def gem():
    return FakeGem()


def write(settings, rel, text):
    path = settings.public_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def asker(settings, gem):
    return PublicAsk(settings, PublicFolder(settings.public_root, settings.data_dir / ".trash"), gem)


def visitor(settings, gem, address="203.0.113.1"):
    """A client of the public app that arrives from `address`."""
    return TestClient(create_public_app(settings, ask=asker(settings, gem)), client=(address, 5000))


def ask(client, question="What do you drink?"):
    return client.post("/api/public/ask", json={"question": question})


def counts(settings):
    return json.loads((settings.data_dir / public_ask.COUNTS_FILE).read_text(encoding="utf-8"))


async def collect(pieces):
    return "".join([piece async for piece in pieces])


# ------------------------------------------------------------------ what it does

def test_off_unless_turned_on(settings, gem):
    write(settings, "about.md", "# About me\n")
    for app in (create_public_app(settings), create_app(settings=settings, gemini=gem)):
        with TestClient(app) as c:
            assert c.get("/api/public").json()["ask"] is None
            assert ask(c).status_code in (404, 405)
    with TestClient(create_app(settings=settings, gemini=gem)) as c:
        assert c.get("/api/me").json()["ask"] is None
    # The public profile's own switch wins.
    off = settings.with_overrides(public_ask=True, public_profile=False)
    with TestClient(create_app(settings=off, gemini=gem)) as c:
        assert ask(c).status_code in (404, 405)
    assert gem.calls == []


def test_it_answers_from_the_public_notes_and_sees_nothing_else(on, store, gem):
    store.create("Zebediah Quux")  # someone in the private circle
    write(on, "later.md", "---\ndraft: true\n---\n\nMy salary is a secret.\n")
    write(on, ".obsidian/x.md", "hidden")
    c = visitor(on, gem)
    assert c.get("/api/public").json()["ask"] == {"per_visitor": 3, "max_chars": MAX_QUESTION}
    response = ask(c, "  What do you drink?\r\n")
    assert response.status_code == 200 and response.text == "They like tea."
    assert response.headers["content-type"].startswith("text/plain") and response.headers["x-questions-left"] == "2"
    [call] = gem.calls
    assert call["question"] == "What do you drink?" and call["max"] == MAX_OUTPUT
    assert "I like tea." in call["system"] and "Trung" in call["system"] and "Builds things" in call["system"]
    for private in ("Zebediah", "salary", "hidden"):
        assert private not in call["system"]
    assert counts(on)["tokens"] == 900 and counts(on)["questions"] == 1


def test_the_local_model_answers_when_it_writes_reply_drafts(on, monkeypatch):
    sent = {}

    async def chunks():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Tea."))], usage=None)
        yield SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=300, completion_tokens=5, total_tokens=305))

    async def create(**kwargs):
        sent.update(kwargs)
        return chunks()

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(local_llm, "client_for", lambda endpoint: fake)
    local = on.with_overrides(provider_overrides=(("reply", "local"),))
    gem = FakeGem()
    assert ask(visitor(local, gem)).text == "Tea."
    assert gem.calls == [] and sent["max_tokens"] == MAX_OUTPUT
    assert "I like tea." in sent["messages"][0]["content"] and sent["messages"][1]["content"] == "What do you drink?"
    assert counts(on)["tokens"] == 305


def test_the_owner_sees_todays_use(on, gem):
    with TestClient(create_app(settings=on, gemini=gem)) as c:
        assert c.get("/api/me").json()["ask"] == {"questions": 0, "tokens": 0, "token_limit": 10_000, "per_visitor": 3}
        assert ask(c).status_code == 200  # the preview at /ask.html asks here
        assert c.get("/api/me").json()["ask"]["tokens"] == 900


# ------------------------------------------------------------------ limits

def test_each_visitor_has_three_questions_a_day(on, gem):
    codes = [ask(visitor(on, gem)).status_code for _ in range(5)]  # a new app each time: a restart changes nothing
    assert codes == [200, 200, 200, 429, 429]
    refused = ask(visitor(on, gem)).json()["detail"]
    assert "your 3 questions" in refused
    assert ask(visitor(on, gem, "203.0.113.2")).status_code == 200
    # All the IPv6 addresses of one network are one visitor.
    codes = [ask(visitor(on, gem, f"2001:db8:1:2::{n}")).status_code for n in range(1, 5)]
    assert codes == [200, 200, 200, 429]
    assert ask(visitor(on, gem, "2001:db8:1:3::1")).status_code == 200
    saved = counts(on)
    assert saved["questions"] == 8 and "203.0.113" not in json.dumps(saved) and "2001" not in json.dumps(saved)

    saved["date"] = "2026-01-01"
    (on.data_dir / public_ask.COUNTS_FILE).write_text(json.dumps(saved), encoding="utf-8")
    assert ask(visitor(on, gem)).status_code == 200  # a new day
    assert counts(on)["questions"] == 1 and counts(on)["salt"] != saved["salt"]


async def test_all_visitors_together_stay_within_the_daily_tokens(on):
    spent = []

    def worst_case(output):
        spent.append(estimate_tokens(gem.calls[-1]["system"]) + output)
        return spent[-1]

    gem = FakeGem(tokens=worst_case)
    public = asker(on, gem)

    async def one(n):
        try:
            pieces, _ = await public.answer("What do you drink?", f"203.0.{n // 250}.{n % 250}")
        except AskError as exc:
            assert exc.status == 429
            return False
        await collect(pieces)
        return True

    for group in range(3):
        await asyncio.gather(*(one(group * 40 + n) for n in range(40)))
    assert sum(spent) == counts(on)["tokens"] <= on.public_ask_tokens
    assert counts(on)["tokens"] > on.public_ask_tokens - 1500  # and not refused long before the limit
    assert len(spent) == counts(on)["questions"] >= 6


@pytest.mark.parametrize("body, headers, status", [
    (json.dumps({"question": "ế" * (MAX_QUESTION + 1)}), {}, 413),
    (json.dumps({"question": "x" * 1_000_000}), {}, 413),
    (json.dumps({"question": " \n "}), {}, 400),
    (json.dumps({"question": 5}), {}, 400),
    ("[]", {}, 400),
    ("not json", {}, 400),
    (json.dumps({"question": "hi"}), {"content-type": "text/plain"}, 415),  # what another website's page could send
])
def test_questions_that_cannot_be_asked_do_not_count(on, gem, body, headers, status):
    c = visitor(on, gem)
    response = c.post("/api/public/ask", content=body, headers={"content-type": "application/json", **headers})
    assert response.status_code == status and isinstance(response.json()["detail"], str)
    assert gem.calls == [] and not (on.data_dir / public_ask.COUNTS_FILE).exists()
    assert ask(c, "ế" * MAX_QUESTION).status_code == 200


def test_other_websites_cannot_ask_through_their_visitors_browsers(on, gem):
    preflight = visitor(on, gem).options("/api/public/ask", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type"})
    assert "POST" not in preflight.headers.get("access-control-allow-methods", "")
    assert preflight.status_code == 400


def test_nothing_published_nothing_to_ask(settings, gem):
    c = visitor(settings.with_overrides(public_ask=True), gem)
    assert ask(c).status_code == 404 and gem.calls == []


# ------------------------------------------------------------------ when it goes wrong

def test_a_model_that_never_answers_costs_the_visitor_nothing(on, caplog):
    broken = FakeGem(error=GeminiError("GEMINI_API_KEY is not set. Add it to backend/.env and restart the server."))
    for _ in range(5):
        response = ask(visitor(on, broken))
        assert response.status_code == 503 and "GEMINI" not in response.text  # nothing about your set-up
    assert "GEMINI_API_KEY is not set" in caplog.text  # you find it in the log
    assert counts(on)["tokens"] == counts(on)["questions"] == 0 and counts(on)["visitors"] == {}
    assert ask(visitor(on, FakeGem())).headers["x-questions-left"] == "2"


def test_an_empty_answer_still_counts_its_tokens(on):
    assert ask(visitor(on, FakeGem(pieces=[], tokens=700))).status_code == 503
    assert counts(on)["tokens"] == 700 and counts(on)["questions"] == 1


async def test_leaving_early_stops_the_model_and_keeps_the_tokens_counted(on):
    gem = FakeGem(pieces=["a"] * 1000)
    pieces, _ = await asker(on, gem).answer("Hi?", "203.0.113.1")
    assert await anext(pieces) == "a"
    await pieces.aclose()
    assert gem.closed == 1
    assert counts(on)["tokens"] >= MAX_OUTPUT


async def test_an_answer_that_breaks_off_is_an_error_and_stays_counted(on):
    pieces, _ = await asker(on, FakeGem(fail_after=1)).answer("Hi?", "203.0.113.1")
    with pytest.raises(RuntimeError):
        await collect(pieces)
    assert counts(on)["tokens"] >= MAX_OUTPUT


def test_a_damaged_count_means_no_more_questions_today(on, gem):
    path = on.data_dir / public_ask.COUNTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")
    assert ask(visitor(on, gem)).status_code == 429 and gem.calls == []
    with TestClient(create_app(settings=on, gemini=gem)) as c:
        assert c.get("/api/me").status_code == 200


# ------------------------------------------------------------------ through a tunnel or proxy

async def test_behind_a_proxy_the_visitor_is_the_address_the_proxy_saw(on, gem):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = PublicServer(create_public_app(on, ask=asker(on, gem)), "127.0.0.1", port)
    assert await server.start()
    while not server.running:
        await asyncio.sleep(0.02)

    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
        async def left(forwarded):
            response = await http.post("/api/public/ask", json={"question": "Hi?"}, headers={"X-Forwarded-For": forwarded})
            return response.headers.get("x-questions-left")

        assert await left("203.0.113.1") == "2"
        assert await left("203.0.113.2") == "2"
        # A visitor can put anything in front; the proxy adds the address it really saw at the end.
        assert await left("198.51.100.7, 203.0.113.1") == "1"
        assert await left("198.51.100.8, 203.0.113.1") == "0"
        assert await left("198.51.100.9, 203.0.113.1") is None
    await server.stop()


# ------------------------------------------------------------------ the notes that are sent

def note(title, body):
    return SimpleNamespace(title=title, body=body)


def test_short_notes_are_sent_whole():
    picked = pick_notes([note("About", "# About\n\nHi.\n\n## Work\n\nCode."), note("FAQ", "Tea.")], "anything")
    assert picked == "=== About ===\n\n# About\n\nHi.\n\n## Work\n\nCode.\n\n=== FAQ ===\n\nTea."


def test_long_notes_are_cut_to_what_the_question_is_about():
    filler = "\n\n".join(f"## Day {n}\n\n{'The weather was the same as the day before. ' * 8}" for n in range(60))
    files = [note("About", "# About me\n\nI build things."),
             note("Diary", f"{filler}\n\n## Trips\n\nI went to Kyoto with the choir.\n\n{filler}")]
    picked = pick_notes(files, "What was the trip to Kyoto like?")
    assert len(picked) < MAX_NOTES + 200
    assert "I build things." in picked and "I went to Kyoto with the choir." in picked
    # Nothing in common with the question: the beginning.
    assert pick_notes(files, "Bạn làm nghề gì?").startswith("=== About ===\n\n# About me\n\nI build things.\n\n=== Diary ===\n\n## Day 0")
    assert len(pick_notes([note("Wall", "x" * 50_000)], "x")) < MAX_NOTES + 200  # one paragraph without a break


@pytest.mark.parametrize("text, measured", [
    ("I like tea, and I build small tools for people who keep notes about the things they love. " * 20, 402),
    ("私はお茶が好きで、小さな道具を作っています。週末は合唱団で歌い、京都へ旅行しました。" * 30, 810),
])
def test_the_estimate_is_more_than_the_notes_take(text, measured):
    """`measured`: the higher count of gemma3:1b and qwen3:0.6b."""
    assert measured < estimate_tokens(text) < 2 * measured
