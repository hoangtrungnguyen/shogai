"""Green flags: the prompt built from everything about a person, the saved reading, and its routes."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from shogai.greenflags import FLAGS_FILE, GreenFlags, build_prompt, render
from shogai.main import create_app
from shogai.schemas import Action, Flag, FlagReport, Prediction, Trait
from shogai.store import HISTORY_DIR, Store, split_frontmatter

REPORT = FlagReport(
    verdict="mostly_green",
    confidence="medium",
    summary="She keeps her word and shows up for you.",
    green_flags=[Flag(flag="Keeps small promises", evidence="Returned the book as promised.", sources=["s1", "[S2]"])],
    watch_outs=[Flag(flag="Often late", evidence="Late twice.", sources=["s99"])],  # s99 does not exist
    characteristics=[Trait(trait="Warm", description="Asks about your family.", sources=["s2"])],
    predictions=[Prediction(behavior="She will offer help when you move.", likelihood="likely",
                            reasoning="She helped Minh move.", sources=["s1"])],
    actions=[Action(action="Invite her to the book club trip", why="It fits your intention.", when="this month")],
    unknowns=["How does she handle disagreement?"],
)


class FakeGem:
    configured = True

    def __init__(self, report=REPORT, error=None):
        self.report, self.error, self.calls = report, error, []

    async def generate_structured(self, *, model, contents, schema, system=None, thinking=None, task="", **_):
        self.calls.append({"contents": contents, "system": system, "schema": schema, "task": task})
        if self.error:
            raise self.error
        return self.report, None


def person_with_notes(store: Store) -> str:
    slug = store.create("Bảo Châu", relationship="friend").slug
    store.add_source(slug, kind="text", title="Book", summary="", markdown="She returned the book as promised.")
    store.add_source(slug, kind="text", title="Dinner", summary="", markdown="She asked about my family.")
    store.add_source(slug, kind="text", title="Stranger", summary="",
                     markdown="Warning: this source does not appear to concern Bảo Châu.")
    store.set_intention(slug, "Become close friends.")
    store.add_follow_up(slug, kind="promise", title="Lend her my camera", day="2026-12-30")
    return slug


def test_prompt_holds_everything_about_the_person(store, settings):
    slug = person_with_notes(store)
    system, task = build_prompt(store, store.get(slug), settings)
    assert "Bảo Châu" in system and settings.language in system
    for text in ("Become close friends.", "Lend her my camera", "returned the book as promised",
                 "asked about my family", "[s1] text — Book", "RELATIONSHIP TO THE USER: friend"):
        assert text in task
    assert "does not appear to concern" not in task  # a source about someone else stays out
    assert task.index("[s2]") < task.index("[s1]")  # newest first


def test_render_cites_only_real_sources():
    md = render(REPORT, SimpleNamespace(name="Bảo Châu"), {"s1", "s2"})
    assert md.startswith("# Green flags · Bảo Châu")
    assert "**Mostly green** · confidence medium" in md
    assert "Returned the book as promised. [s1, s2]" in md
    assert "Late twice." in md and "s99" not in md
    assert "*Likely* — She will offer help when you move." in md
    assert "1. **Invite her to the book club trip** *(this month)*" in md
    assert "## Worth finding out" in md


async def test_assess_saves_the_reading_and_keeps_the_old_one(store, settings):
    slug = person_with_notes(store)
    flags = GreenFlags(store, FakeGem(), settings)
    assert flags.read(slug) is None

    first = await flags.assess(slug)
    assert first["verdict"] == "mostly_green" and first["verdict_label"] == "Mostly green"
    assert first["source_count"] == 3 and first["stale"] is False
    meta, body = split_frontmatter((store.person_dir(slug) / FLAGS_FILE).read_text(encoding="utf-8"))
    assert meta["confidence"] == "medium" and meta["model"] == settings.model_advisor
    assert "Keeps small promises" in body

    store.add_source(slug, kind="text", title="Trip", summary="", markdown="We went hiking.")
    assert flags.read(slug)["stale"] is True

    await flags.assess(slug)
    assert len(list((store.person_dir(slug) / HISTORY_DIR).glob("green-flags-*.md"))) == 1
    assert flags.read(slug)["stale"] is False
    # The reading is the app's opinion, not a note: search never finds it.
    assert store.search("returned book") and not store.search("Keeps small promises")


def test_routes(settings):
    store = Store(settings.data_dir)
    slug = person_with_notes(store)
    gem = FakeGem()
    with TestClient(create_app(settings=settings, gemini=gem)) as client:
        assert client.get(f"/api/people/{slug}/green-flags").json() == {"report": None}
        res = client.post(f"/api/people/{slug}/green-flags")
        assert res.status_code == 200, res.text
        report = res.json()["report"]
        assert report["verdict"] == "mostly_green" and "## What you could do" in report["markdown"]
        assert gem.calls[0]["task"] == "flags" and gem.calls[0]["schema"] is FlagReport
        assert client.get(f"/api/people/{slug}/green-flags").json()["report"]["markdown"] == report["markdown"]
        assert client.post("/api/people/nobody/green-flags").status_code == 404
        assert client.get("/api/people/nobody/green-flags").status_code == 404


def test_model_error_is_a_502(settings):
    store = Store(settings.data_dir)
    slug = person_with_notes(store)
    with TestClient(create_app(settings=settings, gemini=FakeGem(error=RuntimeError("quota")))) as client:
        res = client.post(f"/api/people/{slug}/green-flags")
        assert res.status_code == 502 and "quota" in res.json()["detail"]
        assert client.get(f"/api/people/{slug}/green-flags").json() == {"report": None}
