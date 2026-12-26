"""[[Links]] in what you write about people: their profile, their intention and the notes you consume."""

import json

import pytest
from fastapi.testclient import TestClient

from shogai.advisor import Advisor
from shogai.analyzers import AnalysisResult, render_source_markdown
from shogai.graph import build_graph
from shogai.main import create_app
from shogai.resources import Resources, keep_links, unlinked
from shogai.schemas import Observation, ProfileUpdate, SourceAnalysis
from shogai.synthesis import apply_update

from test_api import FakeGem, wait_job

# Invented people only.


@pytest.fixture
def resources(store):
    """Rosalind and Khoa in the circle, and two books."""
    store.create("Rosalind")
    store.create("Đoàn Minh Khoa", aliases=["Khoa"])
    found = Resources(store)
    found.create("Slow Reading")
    found.create("Deep Work")
    return found


def note(store, slug, body, about=None):
    """A source note of theirs."""
    return store.add_source(slug, kind="text", title="Notes", summary="", markdown=body, note=about).id


def leads(links):
    return {x["target"]: f"{x['to']['kind']}/{x['to']['slug']}" if x["to"] else None for x in links}


def test_pages_say_where_the_links_lead(settings, store, resources):
    with TestClient(create_app(settings=settings, gemini=None)) as c:
        assert c.get("/api/people/rosalind").json()["links"] == []
        raw = c.get("/api/people/rosalind").json()["raw"]
        r = c.put("/api/people/rosalind", json={"markdown": raw.replace(
            "# Rosalind\n", "# Rosalind\n\nLent [[Slow Reading]] to [[Khoa|him]], not [[Nobody]].\n")})
        assert r.status_code == 200, r.text
        profile = {"Slow Reading": "resource/slow-reading", "Khoa": "person/doan-minh-khoa", "Nobody": None}
        assert leads(r.json()["links"]) == profile
        r = c.put("/api/people/rosalind/intention", json={"markdown": "Read [[Deep Work]] together."})
        assert leads(r.json()["links"]) == {**profile, "Deep Work": "resource/deep-work"}
        note(store, "rosalind", "She likes [[deep work]].")
        assert leads(c.get("/api/people/rosalind/sources/s1").json()["links"]) == {"deep work": "resource/deep-work"}
        # The resource's page shows who links to it.
        backlinks = c.get("/api/resources/deep-work").json()["backlinks"]
        assert backlinks == [{"kind": "person", "slug": "rosalind", "name": "Rosalind"}]


def test_a_consumed_note_keeps_its_links(settings, store, resources):
    async def analyze(gem, settings, ctx, item, status):
        facts = [Observation(category="other", statement=item.text or "A page.", evidence="", certainty="confirmed")]
        analysis = SourceAnalysis(title="[[Slow Reading]] from [[Khoa]]", summary="Has [[Slow Reading|a book]].",
                                  about_subject=True, observations=facts)
        return AnalysisResult(item=item, analysis=analysis, markdown=render_source_markdown(item, analysis, ctx.name), model="fake")

    async def merge(gem, settings, person, docs):  # a model that drops every link
        return ProfileUpdate(summary="Reads [[Slow Reading]].", relationship="", aliases=[], tags=[],
                             profile_markdown=f"# {person.name}\n\n- Reads *Slow Reading* [s1]\n",
                             changes=["Added [[Slow Reading]]"])

    app = create_app(settings=settings, gemini=FakeGem(), analyzers={"text": analyze}, synthesizer=merge)
    with TestClient(app) as c:
        r = c.post("/api/ingest", data={
            "person": "rosalind", "thoughts": "Got [[Slow Reading]] from [[Khoa]].",
            "links": json.dumps([{"url": "https://example.org/x", "kind": "text", "note": "For [[resources/deep-work|DW]]"}])})
        job = wait_job(c, r.json()["id"])
        assert job["status"] == "done", job["error"]
        source = c.get("/api/people/rosalind/sources/s1").json()
        person = c.get("/api/people/rosalind").json()
        circle = c.get("/api/graph").json()
    assert source["title"] == "Slow Reading from Khoa" and source["summary"] == "Has a book."
    assert "Got [[Slow Reading]] from [[Khoa]]." in source["markdown"]
    assert person["summary"] == "Reads Slow Reading."
    assert "- Reads *[[Slow Reading]]* [s1]" in person["body"]
    # What the profile doesn't say goes to its References.
    assert person["body"].endswith("## References\n\n- [Đoàn Minh Khoa](../doan-minh-khoa/profile.md)\n- [[Deep Work]]")
    assert job["result"]["changes"] == ["Added Slow Reading", "Linked to Đoàn Minh Khoa, Deep Work (References)"]
    assert circle == {"edges": [{"source": "rosalind", "target": "doan-minh-khoa", "mutual": False}], "unresolved": []}


def test_keep_links_restores_what_a_model_wrote_as_plain_text():
    old = "[[Khoa]] lent [[resources/deep-work|Deep Work]] and `[[Code]]`; [[Gone]]"
    assert keep_links(old, "## Khoa\n\nKhoa lent Deep Work, Code.") == (
        "## Khoa\n\n[[Khoa]] lent [[resources/deep-work|Deep Work]], Code.")
    # Not part of a longer word, nor inside a link; and a link that is still there isn't made twice.
    same = "Deep Works, [Deep Work](https://example.org), [[Khoa]] and Khoa, `Gone`"
    assert keep_links(old, same) == same
    assert unlinked("[[Khoa]] has [[resources/deep-work|Deep Work]] [s1]") == "Khoa has Deep Work [s1]"


def test_a_rewritten_profile_gets_no_dead_links_from_the_notes(store, resources):
    store.save_profile("rosalind", body="# Rosalind\n\nIn the [[Kiln Club]].")
    note(store, "rosalind", "A page.", "Reads [[Deep Work]] at [[Work]]: ![[Kiln.png]]")
    dropped = ProfileUpdate(summary="", relationship="", aliases=[], tags=[], changes=[], profile_markdown=(
        "# Rosalind\n\nIn the Kiln Club. Reads Deep Work at Work (Kiln.png)."))
    # Nothing is called Kiln Club either, but that link was in the profile.
    body = apply_update(store, store.get("rosalind"), dropped).body
    assert "In the [[Kiln Club]]. Reads [[Deep Work]] at Work (Kiln.png)." in body


def test_renaming_a_resource_updates_what_is_written_about_people(store, resources):
    store.save_profile("rosalind", body="# Rosalind\n\n[[Deep Work]], [[deep-work]]\n\n## References\n\n- [[Deep Work]]")
    store.set_intention("rosalind", "Discuss [[Deep Work|it]].")
    sid = note(store, "rosalind", "Has [[deep work]].", "From [[Deep Work]]")
    note(store, "doan-minh-khoa", "Nothing here.")
    before = store.get("rosalind")
    khoa = store.person_dir("doan-minh-khoa") / "profile.md"
    untouched = khoa.stat().st_mtime_ns

    resources.update("deep-work", "Focused Work", "", "")
    after = store.get("rosalind")
    assert after.body.split("\n\n", 1)[1] == "[[Focused Work]], [[deep-work]]\n\n## References\n\n- [[Focused Work]]"
    assert after.intention == "Discuss [[Focused Work|it]]."
    record, text = store.get_source("rosalind", sid)
    assert record.note == "From [[Focused Work]]" and text.strip().endswith("Has [[Focused Work]].")
    assert (after.updated, after.intention_updated) == (before.updated, before.intention_updated)
    history = [p.name.split("-")[0] for p in (store.person_dir("rosalind") / "history").iterdir()]
    assert {"profile", "intention", "s1"} <= set(history)
    assert khoa.stat().st_mtime_ns == untouched


def test_links_in_the_circle(store, resources):
    resources.create("Rosalind")
    resources.create("C# in Depth")
    store.save_profile("doan-minh-khoa", body="# K\n\nHas [[resources/rosalind|the book]].\n\n## References\n\n"
                                              "- [[Slow Reading]]\n- [[C# in Depth]]\n- [[resources/rosalind|x]]\n- [[Nobody]]")
    names = [r.name for r in resources.list()]
    assert build_graph(store, names) == {"edges": [], "unresolved": [{"person": "doan-minh-khoa", "target": "Nobody"}]}
    store.save_profile("doan-minh-khoa", body="# K\n\nMet [[Rosalind]] once.\n\n## References\n\n")
    assert build_graph(store, names)["edges"] == [{"source": "doan-minh-khoa", "target": "rosalind", "mutual": False}]


def test_the_advisor_sees_who_and_what_is_linked(store, resources):
    store.save_profile("rosalind", body="# Rosalind\n\nHas [[Slow Reading]] from [[Khoa]]")
    store.set_intention("rosalind", "Give back [[Deep Work]]")
    note(store, "rosalind", "Knows [[people/doan-minh-khoa]]")
    advisor = Advisor(store, gem=None, settings=None)
    links = "Has [Slow Reading](/resources/slow-reading) from [Khoa](/people/doan-minh-khoa)"
    for text in (advisor.system_prompt(["rosalind"]), advisor.execute_tool("get_person_profile", {"person": "Rosalind"})["profile"]):
        assert links in text and "Give back [Deep Work](/resources/deep-work)" in text and "[[" not in text
    assert "Give back Deep Work" in advisor.system_prompt([])
    source = advisor.execute_tool("get_source", {"person": "rosalind", "source_id": "s1"})
    assert "Knows [Đoàn Minh Khoa](/people/doan-minh-khoa)" in json.dumps(source, ensure_ascii=False)
