"""The feedback service against the Firestore emulator (see conftest.py)."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shogai_feedback.app import CHIPS, VOCAB, create_app, make_store
from shogai_feedback.store import monday

INSTALL_A = "a" * 32
INSTALL_B = "b" * 32


def new_id() -> str:
    return uuid.uuid4().hex


def rating(**fields):
    return {"rating_id": new_id(), "install_id": INSTALL_A, "rating": 4, "chips": ["easy"], "text": "",
            "app_version": "0.3.2", "platform": "macOS 15.3 · app", **fields}


def this_week() -> str:
    return monday(datetime.now(timezone.utc).date()).isoformat()


def usage(**fields):
    return {"install_id": INSTALL_A, "week_start": this_week(), "app_version": "0.3.2", "platform": "macOS 15.3 · app",
            "pages": {"people": 3, "person": 5}, "jobs": {"ingest": {"done": 2, "error": 1}},
            "model_calls": {"text": {"gemini": 2}, "synthesize": {"local": 1}}, **fields}


@pytest.fixture
def service(settings):
    """service(role="ingest", **settings) -> (TestClient, the FeedbackStore it writes to)."""

    def make(role: str = "ingest", **overrides):
        s = settings(role=role, **overrides)
        store = make_store(s)
        return TestClient(create_app(s, store=store)), store

    return make


# ------------------------------------------------------------- validation
def test_rating_is_stored(service):
    client, store = service()
    body = rating(chips=["too_slow", "easy", "easy"], text="  Works\x07 well \n")
    assert client.post("/api/ratings", json=body).json() == {"ok": True}
    (saved,) = store.latest_ratings()
    assert saved["rating"] == 4
    assert saved["chips"] == ["easy", "too_slow"]  # vocab order, once each
    assert saved["text"] == "Works well"  # control characters gone, trimmed
    assert saved["received_at"] is not None


@pytest.mark.parametrize("bad", [
    {"rating": 0}, {"rating": 6}, {"rating": "5"}, {"rating": 4.5},
    {"rating_id": "not-hex"}, {"install_id": "A" * 32}, {"app_version": "../x"},
    {"text": "x" * 1001}, {"platform": "p" * 81},
])
def test_rating_limits(service, bad):
    client, store = service()
    assert client.post("/api/ratings", json=rating(**bad)).status_code == 422
    assert store.latest_ratings() == []


def test_unknown_chips_are_dropped(service):
    client, store = service()
    assert client.post("/api/ratings", json=rating(chips=["made_up", "missing_feature", "Minh Anh"])).status_code == 200
    assert store.latest_ratings()[0]["chips"] == ["missing_feature"]


def test_newer_pages_tasks_and_providers_are_kept(service):
    client, store = service()
    pages = {"org": 4, "resource": 1}
    calls = {"flags": {"gemini": 2}, "public_ask": {"local": 3}, "public_reply": {"server": 1}}
    assert client.post("/api/usage", json=usage(pages=pages, model_calls=calls)).status_code == 200
    (row,) = list(store.stream("usage"))
    assert row["pages"] == pages and row["model_calls"] == calls


def test_unknown_count_keys_are_dropped(service):
    client, store = service()
    body = usage(pages={"person": 2, "/people/minh-anh": 1, "people": 0},
                 jobs={"ingest": {"done": 1, "weird": 4}, "hack": {"done": 1}},
                 model_calls={"text": {"gemini": 1, "openai": 3}, "secret": {"local": 1}})
    assert client.post("/api/usage", json=body).status_code == 200
    (row,) = list(store.stream("usage"))
    assert row["pages"] == {"person": 2}
    assert row["jobs"] == {"ingest": {"done": 1}}
    assert row["model_calls"] == {"text": {"gemini": 1}}


@pytest.mark.parametrize("week_start", ["2020-01-06", (date.today() + timedelta(days=10)).isoformat(), "soon"])
def test_usage_week_must_be_recent(service, week_start):
    client, _ = service()
    assert client.post("/api/usage", json=usage(week_start=week_start)).status_code == 422


def test_body_over_8_kb_is_refused_before_parsing(service):
    client, store = service()
    big = json.dumps(rating(text="x" * 9000))
    response = client.post("/api/ratings", content=big, headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert store.latest_ratings() == []


def test_body_without_length_is_refused(service):
    client, _ = service()

    def chunks():
        yield json.dumps(rating()).encode()

    response = client.post("/api/ratings", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 411


# -------------------------------------------------------------- rate limit
def test_rate_limit_per_address(service):
    client, _ = service(rate_limit="3/hour")
    codes = [client.post("/api/ratings", json=rating()).status_code for _ in range(3)]
    codes.append(client.post("/api/usage", json=usage()).status_code)  # the routes share one limit
    assert codes == [200, 200, 200, 429]


def test_rate_limit_counts_cloud_runs_address(service):
    client, _ = service(rate_limit="1/hour", trust_forwarded=True)

    def post(forwarded: str) -> int:
        return client.post("/api/ratings", json=rating(), headers={"X-Forwarded-For": forwarded}).status_code

    assert post("1.1.1.1, 203.0.113.5") == 200
    assert post("9.9.9.9, 203.0.113.5") == 429  # what the caller wrote in front does not make a new address
    assert post("203.0.113.6") == 200


# ------------------------------------------------------------- idempotence
def test_resent_rating_is_stored_once(service):
    client, store = service()
    body = rating()
    for _ in range(3):
        assert client.post("/api/ratings", json=body).status_code == 200
    assert store.overall()["count"] == 1


def test_usage_retry_replaces_the_row(service):
    client, store = service()
    client.post("/api/usage", json=usage(pages={"people": 1}))
    client.post("/api/usage", json=usage(pages={"people": 7}))
    rows = list(store.stream("usage"))
    assert len(rows) == 1 and rows[0]["pages"] == {"people": 7} and rows[0]["total_pages"] == 7


# ------------------------------------------------------------------ delete
def test_delete_removes_only_that_install(service):
    client, store = service()
    for install in (INSTALL_A, INSTALL_B):
        client.post("/api/ratings", json=rating(install_id=install))
        client.post("/api/ratings", json=rating(install_id=install))
        client.post("/api/usage", json=usage(install_id=install))
    response = client.delete("/api/installs", headers={"X-Install-Id": INSTALL_A})
    assert response.json() == {"deleted": 3}
    assert {r["install_id"] for r in store.latest_ratings()} == {INSTALL_B}
    assert [r["install_id"] for r in store.stream("usage")] == [INSTALL_B]
    assert client.delete("/api/installs", headers={"X-Install-Id": INSTALL_A}).json() == {"deleted": 0}


def test_delete_needs_an_install_id_header(service):
    client, _ = service()
    assert client.delete("/api/installs").status_code == 422
    assert client.delete("/api/installs", headers={"X-Install-Id": "../../all"}).status_code == 422
    assert client.delete(f"/api/installs/{INSTALL_A}").status_code in (404, 405)  # never in the path


# ------------------------------------------------------------------- roles
def test_ingest_role_has_no_admin_routes(service):
    client, _ = service("ingest")
    assert client.get("/health").json()["role"] == "ingest"
    assert client.get("/").status_code == 404
    assert client.get("/export.csv").status_code == 404


def test_admin_role_has_no_ingest_routes(service):
    client, _ = service("admin")
    assert client.get("/health").json()["role"] == "admin"
    assert client.post("/api/ratings", json=rating()).status_code in (404, 405)
    assert client.post("/api/usage", json=usage()).status_code in (404, 405)
    assert client.delete("/api/installs", headers={"X-Install-Id": INSTALL_A}).status_code in (404, 405)


def test_no_api_docs_on_either_role(service):
    for role in ("ingest", "admin"):
        client, _ = service(role)
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


# ----------------------------------------------------------- admin summary
def test_summary_numbers(service, settings):
    s = settings(role="ingest")
    store = make_store(s)
    ingest = TestClient(create_app(s, store=store))
    admin = TestClient(create_app(s.model_copy(update={"role": "admin"}), store=store))
    for value, version, chips in [(5, "0.3.2", ["easy", "helpful_advice"]), (3, "0.3.2", ["too_slow"]),
                                  (4, "0.3.10", ["easy"]), (2, "0.3.1", [])]:
        assert ingest.post("/api/ratings", json=rating(rating=value, app_version=version, chips=chips)).status_code == 200
    ingest.post("/api/usage", json=usage())
    ingest.post("/api/usage", json=usage(install_id=INSTALL_B, pages={"people": 1}, jobs={"rebuild": {"error": 2}},
                                         model_calls={}))

    overall = store.overall()
    assert overall == {"count": 4, "average": 3.5, "usage_rows": 2}
    assert all(type(v) is int for v in (overall["count"], overall["usage_rows"]))
    assert store.by_version() == [{"version": "0.3.10", "count": 1, "average": 4.0},
                                  {"version": "0.3.2", "count": 2, "average": 4.0},
                                  {"version": "0.3.1", "count": 1, "average": 2.0}]
    chips = store.chip_counts(CHIPS)
    assert chips["easy"] == 2 and chips["too_slow"] == 1 and chips["confusing"] == 0
    assert store.weekly(datetime.now(timezone.utc).date()) == [
        {"week": this_week(), "installs": 2, "pages": 9, "jobs": 5, "errors": 3, "model_calls": 3}]

    page = admin.get("/")
    assert page.status_code == 200
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    text = page.text
    assert ">4</div>" in text and "average 3.50" in text
    assert "0.3.10" in text and "Helpful advice" in text and this_week() in text
    assert "★★★★★" in text


def test_empty_summary(service):
    client, store = service("admin")
    assert store.overall() == {"count": 0, "average": None, "usage_rows": 0}
    assert store.by_version() == [] and set(store.chip_counts(CHIPS).values()) == {0}
    text = client.get("/").text
    assert ">0</div>" in text and "average –" in text and "0.0" not in text


def test_admin_page_escapes_text(service, settings):
    s = settings()
    store = make_store(s)
    TestClient(create_app(s, store=store)).post("/api/ratings", json=rating(text="<script>alert(1)</script>"))
    page = TestClient(create_app(s.model_copy(update={"role": "admin"}), store=store)).get("/").text
    assert "<script>alert" not in page and "&lt;script&gt;alert(1)" in page


def test_csv_export(service, settings):
    s = settings()
    store = make_store(s)
    ingest = TestClient(create_app(s, store=store))
    admin = TestClient(create_app(s.model_copy(update={"role": "admin"}), store=store))
    first = rating(rating=5, chips=["easy", "too_slow"], text="=HYPERLINK(\"x\")")
    ingest.post("/api/ratings", json=first)
    ingest.post("/api/usage", json=usage())

    response = admin.get("/export.csv?collection=ratings")
    assert response.headers["content-type"].startswith("text/csv")
    assert 'filename="shogai-ratings.csv"' in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 1
    assert rows[0]["rating_id"] == first["rating_id"] and rows[0]["rating"] == "5"
    assert rows[0]["chips"] == "easy;too_slow"
    assert rows[0]["text"] == "'=HYPERLINK(\"x\")"  # a spreadsheet shows it, never runs it

    usage_rows = list(csv.DictReader(io.StringIO(admin.get("/export.csv?collection=usage").text)))
    assert len(usage_rows) == 1 and usage_rows[0]["total_jobs"] == "3"
    assert json.loads(usage_rows[0]["pages"]) == {"people": 3, "person": 5}
    assert admin.get("/export.csv?collection=people").status_code == 422


def test_vocab_is_well_formed():
    assert len(CHIPS) == len(set(CHIPS)) == 9
    assert {"chips", "pages", "jobs", "outcomes", "tasks", "providers"} <= set(VOCAB)
    for key in ("pages", "jobs", "outcomes", "tasks", "providers"):
        assert len(VOCAB[key]) == len(set(VOCAB[key]))
    assert (Path(__file__).parent.parent / "shogai_feedback" / "vocab.json").is_file()


def test_deploy_makes_the_composite_indexes():
    """The emulator never asks for a composite index; Firestore refuses the admin page's filtered average and sums
    without one (a 500 on the first deploy). deploy-gcp.sh makes exactly the ones store.py's queries need."""
    script = (Path(__file__).parent.parent / "deploy-gcp.sh").read_text()
    made = {tuple(line.split("#")[0].split()[1:]) for line in script.splitlines() if line.startswith("index ")}
    assert made == {
        ("ratings", "app_version", "rating"),  # by_version: average rating where app_version ==
        ("usage", "week", "total_errors", "total_jobs", "total_model_calls", "total_pages"),  # weekly: sums where week ==
    }
