"""Feedback (TSK-009.10): consent first, the quick form's timing, the outbox, the weekly counts, and the routes. The
feedback service is an httpx.MockTransport: nothing leaves this machine."""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tenacity import wait_none

from shogai import greenflags, public_ask, usage
from shogai.config import PROJECT_DIR
from shogai.feedback import CHIPS, FEEDBACK_FILE, VOCAB, Feedback, monday
from shogai.jobs import JobManager
from shogai.main import create_app

URL = "https://feedback.test"
MONDAY = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)  # a Monday


class Service:
    """A fake feedback service: records every request; `fail` makes it answer 503 (or raise, for "offline")."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.fail: str | None = None  # None | "503" | "offline" | "422"

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail == "offline":
            raise httpx.ConnectError("no network", request=request)
        self.requests.append(request)
        if self.fail:
            return httpx.Response(int(self.fail), json={"detail": "nope"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"deleted": 3})
        return httpx.Response(200, json={"ok": True})

    def bodies(self, path: str) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.url.path == path]


class Clock:
    def __init__(self, now: datetime = MONDAY):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Dice(random.Random):
    """random() always gives `value`."""

    def __init__(self, value: float):
        super().__init__()
        self.value = value

    def random(self) -> float:
        return self.value


@pytest.fixture
def service():
    return Service()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def fb_settings(settings):
    return settings.with_overrides(feedback_url=URL)


@pytest.fixture
def make_feedback(fb_settings, service, clock):
    def make(settings=None, rng=None):
        return Feedback(settings or fb_settings, transport=httpx.MockTransport(service.handler), clock=clock,
                        rng=rng or Dice(0.0), retry_wait=wait_none())

    return make


def state_text(settings) -> str:
    path = settings.data_dir / FEEDBACK_FILE
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ----------------------------------------------------------------- consent
@pytest.mark.parametrize("decision", [None, False])
async def test_without_consent_nothing_is_counted_or_sent(make_feedback, fb_settings, service, decision):
    fb = make_feedback()
    if decision is not None:
        fb.set_consent(decision)
    assert not fb.count_page("person")
    assert not fb.count_job("ingest", "done")
    assert not fb.count_model_call("text", "gemini")
    fb.mark_shown()
    with pytest.raises(Exception):
        fb.add_rating(5, [], "")
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    assert service.requests == []
    assert not fb.prompt_due()
    if decision is None:
        assert not (fb_settings.data_dir / FEEDBACK_FILE).exists()  # undecided: not even a file
    else:
        assert json.loads(state_text(fb_settings))["counts"] == {"pages": {}, "jobs": {}, "model_calls": {}}


def test_allow_makes_an_install_id_and_keeps_it(make_feedback, fb_settings):
    fb = make_feedback()
    assert fb.install_id is None
    fb.set_consent(True)
    install = fb.install_id
    assert install and len(install) == 32
    fb.set_consent(False)
    fb.set_consent(True)
    assert fb.install_id == install  # Delete what I've sent still finds what went before
    assert make_feedback().install_id == install  # saved


def test_consent_off_clears_counts_and_outbox(make_feedback, fb_settings):
    fb = make_feedback()
    fb.set_consent(True)
    fb.count_page("person")
    fb.count_job("ingest", "error")
    fb.add_rating(4, ["easy"], "nice")
    fb.mark_shown()
    fb.set_consent(False)
    saved = json.loads(state_text(fb_settings))
    assert saved["consent"] is False
    assert saved["counts"] == {"pages": {}, "jobs": {}, "model_calls": {}}
    assert saved["outbox"] == [] and saved["usage_outbox"] == [] and saved["shown"] == []
    assert "nice" not in state_text(fb_settings)


# ------------------------------------------------------------------- slugs
def test_slugs_and_paths_are_never_counted(make_feedback, fb_settings):
    fb = make_feedback()
    fb.set_consent(True)
    for template in ("/people/minh-anh", "minh-anh", "people/minh-anh/review", "Minh Anh"):
        assert not fb.count_page(template)
    assert not fb.count_job("minh-anh", "done")
    assert not fb.count_model_call("minh-anh", "gemini")
    assert not fb.count_model_call("text", "minh-anh")
    assert fb.count_page("person")
    assert "minh" not in state_text(fb_settings).lower()


async def test_what_is_sent_has_no_personal_data(make_feedback, service, clock):
    fb = make_feedback()
    fb.set_consent(True)
    fb.count_page("person")
    fb.count_page("/people/minh-anh")
    fb.count_job("ingest", "done")
    fb.count_model_call("text", "local")
    fb.add_rating(5, ["helpful_advice"], "Great")
    clock.now += timedelta(days=7)
    await fb.send_pending()
    (rating,) = service.bodies("/api/ratings")
    (week,) = service.bodies("/api/usage")
    assert set(rating) == {"rating_id", "install_id", "rating", "chips", "text", "app_version", "platform"}
    assert set(week) == {"install_id", "week_start", "app_version", "platform", "pages", "jobs", "model_calls"}
    assert week["pages"] == {"person": 1}
    assert "minh" not in json.dumps([rating, week]).lower()
    assert "·" in rating["platform"]


# -------------------------------------------------------------- the prompt
def test_prompt_at_most_twice_a_week_and_not_within_a_day(make_feedback, clock):
    fb = make_feedback()
    fb.set_consent(True)
    assert fb.prompt_due()
    fb.mark_shown()
    clock.now += timedelta(hours=23)
    assert not fb.prompt_due()  # within 24 hours
    clock.now += timedelta(hours=2)
    assert fb.prompt_due()
    fb.mark_shown()  # second time in this week
    for hours in (25, 49, 100):
        assert not fb.prompt_due(now=clock.now + timedelta(hours=hours))
    clock.now = MONDAY + timedelta(days=7, minutes=1)  # the first show is now over 7 days old
    assert fb.prompt_due()


def test_prompt_comes_at_random(make_feedback):
    fb = make_feedback(rng=Dice(0.9))
    fb.set_consent(True)
    assert not fb.prompt_due()
    assert fb.prompt_due(rng=Dice(0.1))
    seeded = make_feedback(rng=random.Random(7))
    seeded.set_consent(True)
    hits = sum(seeded.prompt_due() for _ in range(1000))
    assert 200 < hits < 400  # about 30% of checks


def test_prompt_needs_consent(make_feedback):
    fb = make_feedback()
    assert not fb.prompt_due()
    fb.set_consent(False)
    assert not fb.prompt_due()


# -------------------------------------------------------------- the outbox
async def test_outbox_sends_once_and_survives_a_failure(make_feedback, service, fb_settings):
    fb = make_feedback()
    fb.set_consent(True)
    first = fb.add_rating(5, ["easy", "too_slow"], "  Works  ")
    service.fail = "offline"
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    assert fb.waiting(first)
    service.fail = "503"
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    assert len(service.requests) == 3  # tenacity tried three times
    assert fb.waiting(first)
    assert make_feedback().waiting(first)  # kept on disk

    service.fail, service.requests = None, []
    second = fb.add_rating(2, [], "")
    assert await fb.send_pending() == {"ratings": 2, "usage": 0}
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    bodies = service.bodies("/api/ratings")
    assert [b["rating_id"] for b in bodies] == [first, second]
    assert bodies[0]["chips"] == ["easy", "too_slow"] and bodies[0]["text"] == "Works"
    assert not fb.waiting(first) and not fb.waiting(second)
    assert json.loads(state_text(fb_settings))["last_rating_sent"]


async def test_concurrent_sends_send_each_rating_once(make_feedback, service):
    fb = make_feedback()
    fb.set_consent(True)
    ids = [fb.add_rating(4, [], "") for _ in range(3)]
    await asyncio.gather(fb.send_pending(), fb.send_pending(), fb.send_pending())
    assert sorted(b["rating_id"] for b in service.bodies("/api/ratings")) == sorted(ids)


async def test_a_refused_rating_is_dropped(make_feedback, service):
    fb = make_feedback()
    fb.set_consent(True)
    rid = fb.add_rating(3, [], "")
    service.fail = "422"
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    assert not fb.waiting(rid)  # it would never be taken: not kept forever
    assert len(service.requests) == 1  # and not retried


def test_unknown_chip_is_refused(make_feedback):
    fb = make_feedback()
    fb.set_consent(True)
    with pytest.raises(ValueError):
        fb.add_rating(4, ["easy", "made_up"], "")
    with pytest.raises(ValueError):
        fb.add_rating(6, [], "")


# ------------------------------------------------------------ weekly usage
async def test_weekly_usage_goes_once_the_week_is_over(make_feedback, service, clock, fb_settings):
    fb = make_feedback()
    clock.now = MONDAY + timedelta(days=2)  # Allowed on a Wednesday: the week still starts on Monday
    fb.set_consent(True)
    for _ in range(3):
        fb.count_page("advisor")
    fb.count_page("person")
    fb.count_job("ingest", "done")
    fb.count_job("ingest", "error")
    fb.count_model_call("text", "gemini")
    fb.count_model_call("synthesize", "local")
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}  # the week is not over
    assert service.requests == []

    clock.now = MONDAY + timedelta(days=7, hours=1)
    fb.count_page("people")  # a new week: last week's counts wait in the outbox, this one starts at 1
    assert await fb.send_pending() == {"ratings": 0, "usage": 1}
    (week,) = service.bodies("/api/usage")
    assert week["week_start"] == "2026-12-14"
    assert week["install_id"] == fb.install_id
    assert week["pages"] == {"advisor": 3, "person": 1}
    assert week["jobs"] == {"ingest": {"done": 1, "error": 1}}
    assert week["model_calls"] == {"text": {"gemini": 1}, "synthesize": {"local": 1}}
    saved = json.loads(state_text(fb_settings))
    assert saved["counts"]["pages"] == {"people": 1} and saved["week_start"] == "2026-12-21"
    assert saved["last_usage_sent"]
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}


async def test_an_empty_week_sends_nothing(make_feedback, service, clock):
    fb = make_feedback()
    fb.set_consent(True)
    clock.now += timedelta(days=21)
    assert await fb.send_pending() == {"ratings": 0, "usage": 0}
    assert service.requests == []


async def test_a_week_that_fails_to_send_waits(make_feedback, service, clock):
    fb = make_feedback()
    fb.set_consent(True)
    fb.count_page("models")
    clock.now += timedelta(days=8)
    service.fail = "offline"
    await fb.send_pending()
    service.fail = None
    clock.now += timedelta(days=8)  # another week, with nothing counted
    assert await fb.send_pending() == {"ratings": 0, "usage": 1}
    assert service.bodies("/api/usage")[0]["week_start"] == monday(MONDAY.date()).isoformat()


# ------------------------------------------------------------------- hooks
async def test_jobs_and_model_calls_are_counted_through_their_hooks(make_feedback, fb_settings, clock):
    fb = make_feedback()
    jobs = JobManager(on_finish=fb.count_job)
    usage.on_record(fb_settings.usage_log_path, fb.count_model_call)
    try:
        job = jobs.create("ingest", "minh-anh", "Minh Anh", "Consume")
        await job.finish("done", {"type": "done"})  # no consent yet: not counted
        usage.record(fb_settings.usage_log_path, provider="gemini", model="m", task="text")
        fb.set_consent(True)
        job = jobs.create("ingest", "minh-anh", "Minh Anh", "Consume")
        await job.finish("error", {"type": "error", "message": "Minh Anh's photo failed"})
        usage.record(fb_settings.usage_log_path, provider="local", model="m", task="synthesize")
        counts = json.loads(state_text(fb_settings))["counts"]
        assert counts["jobs"] == {"ingest": {"error": 1}}
        assert counts["model_calls"] == {"synthesize": {"local": 1}}
        assert "minh" not in state_text(fb_settings).lower()
    finally:
        usage.on_record(fb_settings.usage_log_path, None)


async def test_a_broken_counter_never_breaks_a_job(fb_settings):
    def broken(*_):
        raise RuntimeError("boom")

    job = JobManager(on_finish=broken).create("library", "", "Library", "Scan")
    await job.finish("done", {"type": "done", "result": {}})
    assert job.status == "done"


# ------------------------------------------------------------------ routes
@pytest.fixture
def api(fb_settings, make_feedback):
    def make(settings=None):
        settings = settings or fb_settings
        return TestClient(create_app(settings, feedback=make_feedback(settings)))

    return make


def test_routes_404_when_off(settings, api):
    for off in (settings.with_overrides(feedback_url=None), settings.with_overrides(feedback_url=URL, offline=True)):
        client = api(off)
        assert client.get("/api/health").json()["feedback"] is False
        assert client.get("/api/feedback").status_code == 404
        assert client.put("/api/feedback/consent", json={"allow": True}).status_code == 404
        assert client.post("/api/feedback/shown").status_code == 404
        assert client.post("/api/feedback", json={"rating": 5}).status_code == 404
        assert client.post("/api/feedback/page", json={"template": "person"}).status_code == 404
        assert client.delete("/api/feedback/sent").status_code == 404


def test_off_spelled_in_env(monkeypatch):
    from shogai.config import DEFAULT_FEEDBACK_URL, load_settings

    for value in ("off", "OFF", "0", "false"):
        monkeypatch.setenv("SHOGAI_FEEDBACK_URL", value)
        assert load_settings().feedback_url is None
    monkeypatch.setenv("SHOGAI_FEEDBACK_URL", "https://x.run.app/")
    assert load_settings().feedback_url == "https://x.run.app"
    monkeypatch.delenv("SHOGAI_FEEDBACK_URL")  # unset: the developer's deployed service, over HTTPS
    assert load_settings().feedback_url == DEFAULT_FEEDBACK_URL
    assert DEFAULT_FEEDBACK_URL.startswith("https://") and DEFAULT_FEEDBACK_URL.endswith(".run.app")


def test_fresh_app_asks_first_and_refuses_a_rating(api, service):
    client = api()
    assert client.get("/api/health").json()["feedback"] is True
    info = client.get("/api/feedback").json()
    assert info["consent"] is None and info["install_id"] is None and info["prompt_due"] is False
    assert [c["id"] for c in info["chips"]] == CHIPS
    assert client.post("/api/feedback", json={"rating": 5}).status_code == 409
    assert client.post("/api/feedback/page", json={"template": "person"}).json() == {"counted": False}
    assert service.requests == []


def test_rating_through_the_api(api, service, fb_settings):
    client = api()
    info = client.put("/api/feedback/consent", json={"allow": True}).json()
    assert info["consent"] is True and len(info["install_id"]) == 32
    assert client.post("/api/feedback", json={"rating": 6}).status_code == 422
    assert client.post("/api/feedback", json={"rating": 4, "chips": ["nope"]}).status_code == 422
    assert client.post("/api/feedback", json={"rating": 4, "text": "x" * 1001}).status_code == 422
    assert client.post("/api/feedback", json={"rating": 4, "chips": ["easy"], "text": "Nice"}).json() == {"sent": True}
    (body,) = service.bodies("/api/ratings")
    assert body["rating"] == 4 and body["chips"] == ["easy"] and body["text"] == "Nice"
    assert body["install_id"] == info["install_id"]

    service.fail = "offline"
    assert client.post("/api/feedback", json={"rating": 3}).json() == {"sent": False}
    assert client.get("/api/feedback").json()["waiting"] == 1


def test_page_counts_through_the_api(api, fb_settings):
    client = api()
    client.put("/api/feedback/consent", json={"allow": True})
    assert client.post("/api/feedback/page", json={"template": "person"}).json() == {"counted": True}
    assert client.post("/api/feedback/page", json={"template": "/people/minh-anh"}).status_code == 422
    assert json.loads(state_text(fb_settings))["counts"]["pages"] == {"person": 1}


def test_shown_through_the_api(api, fb_settings):
    client = api()
    client.put("/api/feedback/consent", json={"allow": True})
    assert client.post("/api/feedback/shown").json() == {"ok": True}
    assert len(json.loads(state_text(fb_settings))["shown"]) == 1
    assert client.get("/api/feedback").json()["prompt_due"] is False  # just shown


def test_delete_what_was_sent(api, service):
    client = api()
    assert client.delete("/api/feedback/sent").json() == {"deleted": 0}  # nothing ever sent: no request
    assert service.requests == []
    install = client.put("/api/feedback/consent", json={"allow": True}).json()["install_id"]
    client.put("/api/feedback/consent", json={"allow": False})  # works after turning it off too
    assert client.delete("/api/feedback/sent").json() == {"deleted": 3}
    (request,) = service.requests
    assert request.method == "DELETE" and request.url.path == "/api/installs"
    assert request.headers["X-Install-Id"] == install and install not in str(request.url)
    service.fail = "offline"
    assert client.delete("/api/feedback/sent").status_code == 502


def test_lifespan_starts_and_stops_the_sender(api, service):
    with api() as client:
        assert client.app.state.feedback._scheduler is not None
    assert client.app.state.feedback._scheduler is None
    assert service.requests == []  # no consent: the startup run sent nothing


# ------------------------------------------------------------------- vocab
def test_vocab_matches_the_service():
    service_vocab = PROJECT_DIR / "feedback" / "shogai_feedback" / "vocab.json"
    assert json.loads(service_vocab.read_text(encoding="utf-8")) == VOCAB


def test_vocab_covers_what_the_app_counts():
    """A job, model task or provider that is not in the vocabulary is silently not counted: a new one must be added."""
    package = Path(__file__).parent.parent / "shogai"
    source = "".join(path.read_text(encoding="utf-8") for path in sorted(package.rglob("*.py")))
    assert set(re.findall(r'jobs\.create\("(\w+)"', source)) == set(VOCAB["jobs"])
    tasks = set(re.findall(r'\btask="(\w+)"', source)) | {greenflags.JOB, public_ask.TASK}
    assert len(tasks) > 5 and tasks <= set(VOCAB["tasks"])
    assert set(re.findall(r'\bprovider="(\w+)"', source)) == set(VOCAB["providers"])
