"""TSK-002.6: the local advisor looks things up before the model answers, and the review chat's edits survive
passages copied without their Markdown marks."""

import pytest
from fastapi.testclient import TestClient

from shogai import local_llm
from shogai.advisor import Advisor, LookupPlan, LookupTopic
from shogai.corrections import Corrector, replace_once
from shogai.main import create_app
from shogai.store import InvalidValue

from test_api import parse_sse
from test_local_provider import FakeLocal, chunk, local


@pytest.fixture
def circle(store):
    store.create("Abigail Võ", relationship="friend")
    store.save_profile("abigail-vo", body="# Abigail Võ\n\n- Works at VPBank as a business analyst [s1]\n"
                                          "- Rides motorcycles [s1]\n")
    store.create("Akinaga")
    store.save_profile("akinaga", body="# Akinaga\n\n- **Role / Occupation:** Project Manager (PM) at Ohmidas [s1]\n"
                                       "- Likes beer; his favourite drink is Asahi [s1]\n")
    store.create("Trần Bảo Ngọc", aliases=["Bé Na"])
    store.save_profile("tran-bao-ngoc", body="# Trần Bảo Ngọc\n\n- Drinks green tea [s1]\n")
    return store


def plan(*topics):
    async def fake(*_args, **_kwargs):
        return LookupPlan(topics=[LookupTopic(words=w, translated=t) for w, t in topics])
    return fake


def test_people_named_with_or_without_accents_and_by_nickname(settings, circle):
    adv = Advisor(circle, None, settings)
    assert adv.mentioned_people("Compare Abigail Võ and Akinaga") == ["abigail-vo", "akinaga"]
    assert adv.mentioned_people("what does abigail vo like?") == ["abigail-vo"]
    assert adv.mentioned_people("Is Bé Na free on Sunday?") == ["tran-bao-ngoc"]
    assert adv.mentioned_people("who likes beer?") == []


async def test_searches_keep_only_words_from_the_message(settings, circle, monkeypatch):
    adv = Advisor(circle, None, settings)
    # small models pad the plan with the prompt's examples: "company" is not in the message
    monkeypatch.setattr(local_llm, "structured", plan(("xe máy", "motorcycle"), ("company", "company")))
    assert await adv.plan_searches("Ai trong danh sách của tôi thích xe máy?") == ["motorcycle", "xe máy"]
    monkeypatch.setattr(local_llm, "structured", plan(("Hi", "Hi")))
    assert await adv.plan_searches("Hi") == []


async def test_capitalised_words_are_searched_but_not_names(settings, circle, monkeypatch):
    adv = Advisor(circle, None, settings)
    monkeypatch.setattr(local_llm, "structured", plan())
    assert await adv.plan_searches("Which of my contacts work at Ohmidas?") == ["Ohmidas"]
    assert await adv.plan_searches("Does Akinaga know anyone at VPBank?", ["Akinaga"]) == ["VPBank"]
    assert await adv.plan_searches("What did the last note say? Quote the source.") == []  # a sentence's first word


async def test_a_failed_plan_still_searches_capitalised_words(settings, circle):
    # settings point at a port nothing listens on: the planning call fails
    assert await Advisor(circle, None, settings).plan_searches("Who works at FPT?") == ["FPT"]


def test_searches_for_named_people_stay_within_their_notes(settings, circle):
    adv = Advisor(circle, None, settings)
    everyone = adv.execute_tool("search_notes", {"query": "drinks beer likes"})
    assert {r["person"] for r in everyone["results"]} == {"akinaga", "tran-bao-ngoc"}
    theirs = adv.execute_tool("search_notes", {"query": "drinks beer likes", "people": ["Akinaga"]})
    assert {r["person"] for r in theirs["results"]} == {"akinaga"}


def test_local_chat_hands_over_lookups_already_done(settings, circle, monkeypatch):
    model = FakeLocal([[chunk("Akinaga likes beer [s1].")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(local_llm, "structured", plan(("drink", "drink")))
    s = local(settings, "advisor").with_overrides(local_web="off")
    with TestClient(create_app(settings=s)) as c:
        body = {"messages": [{"role": "user", "content": "What does Akinaga like to drink?"}]}
        events = parse_sse(c.post("/api/chat", json=body).text)
    assert [e.get("label") for e in events if e["type"] == "tool"] == [
        "Reading Akinaga's profile", "Searching notes for “drink”"]
    assert events[-2:] == [{"type": "text", "delta": "Akinaga likes beer [s1]."}, {"type": "done"}]
    convo = model.calls[0]["messages"]
    calls = convo[2]["tool_calls"]  # system, user, then the lookups as one assistant turn
    assert [c["function"]["name"] for c in calls] == ["get_person_profile", "search_notes"]
    assert "Likes beer" in convo[3]["content"] and "## Source Log" not in convo[3]["content"]
    assert convo[4]["role"] == "tool" and "akinaga" in convo[4]["content"]
    assert model.calls[0]["tools"]  # it may still look up more


def test_small_talk_gets_no_lookups(settings, circle, monkeypatch):
    model = FakeLocal([[chunk("Hello!")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(local_llm, "structured", plan(("Hi", "Hi")))
    with TestClient(create_app(settings=local(settings, "advisor").with_overrides(local_web="off"))) as c:
        events = parse_sse(c.post("/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]}).text)
    assert events == [{"type": "text", "delta": "Hello!"}, {"type": "done"}]
    assert [m["role"] for m in model.calls[0]["messages"]] == ["system", "user"]


# ------------------------------------------------------------------ review chat: loose matching

PROFILE = "## At a Glance\n\n- **Role / Occupation:** Project Manager (PM) at Ohmidas [s1]\n- Likes `beer` [s1]\n"


def test_a_passage_copied_without_bold_still_matches_and_keeps_the_bold():
    out = replace_once(PROFILE, "Role / Occupation: Project Manager (PM) at Ohmidas",
                       "Role / Occupation: CTO of Ohmidas", "profile.md")
    assert "- **Role / Occupation:** CTO of Ohmidas [s1]\n" in out
    assert replace_once(PROFILE, "Likes beer", "Likes sake", "profile.md").endswith("- Likes `sake` [s1]\n")


def test_loose_matching_ignores_line_breaks_and_extra_spaces():
    text = "He moved to\nHà Nội  in 2020.\n"
    assert replace_once(text, "moved to Hà Nội in 2020", "moved to Đà Nẵng in 2020", "x") == \
        "He moved to\nĐà Nẵng  in 2020.\n"  # the file's own spacing stays
    assert replace_once(text, "in 2020", "in 2020 for work", "x") == "He moved to\nHà Nội  in 2020 for work.\n"


def test_loose_matching_refuses_what_it_cannot_do_safely():
    with pytest.raises(InvalidValue, match="occurs 2 times"):
        replace_once("**A:** x\n**A:** x\n", "A: x", "A: y", "x")
    with pytest.raises(InvalidValue, match="with its \\*\\* and ` marks"):
        # the change would cut through the bold label and leave its ** unbalanced
        replace_once(PROFILE, "Occupation: Project", "Job: Lead", "profile.md")
    with pytest.raises(InvalidValue, match="differ only"):
        replace_once(PROFILE, "Likes beer", "Likes `beer`", "profile.md")
    with pytest.raises(InvalidValue, match="not found"):
        replace_once(PROFILE, "Likes wine", "Likes sake", "profile.md")


def test_review_tool_fixes_a_profile_copied_without_marks(settings, circle):
    corrector = Corrector(circle, None, settings)
    result, events = corrector.execute("akinaga", "replace_in_profile", {
        "old_text": "Role / Occupation: Project Manager (PM) at Ohmidas", "new_text": "Role / Occupation: CTO of Ohmidas"})
    assert result["ok"] and events[0]["type"] == "change"
    assert "- **Role / Occupation:** CTO of Ohmidas [s1]" in circle.get("akinaga").body


# ------------------------------------------------------------------ advisor: opening the note asked about

def add_notes(store, slug, *titles):
    for t in titles:
        store.add_source(slug, kind="text", title=t, summary=t, markdown=f"# {t}\n\n{t} in detail.\n")


def test_a_question_about_a_note_opens_the_cited_or_newest_source(settings, circle):
    add_notes(circle, "abigail-vo", "Contact note", "Bike chat")
    adv = Advisor(circle, None, settings)
    assert adv.sources_asked_for("Quote the most recent note about Abigail Võ", "abigail-vo") == ["s2"]
    assert adv.sources_asked_for("Trích ghi chú mới nhất về Abigail", "abigail-vo") == ["s2"]
    assert adv.sources_asked_for("What does [s1] say about Abigail?", "abigail-vo") == ["s1"]
    assert adv.sources_asked_for("What does Abigail like?", "abigail-vo") == []
    assert adv.sources_asked_for("Quote the latest note", None) == []
    assert adv.sources_asked_for("Quote her latest note", "akinaga") == []  # no sources yet
    circle.add_source("abigail-vo", kind="academic", title="TikTok link", summary="Not about her.",
                      markdown="# TikTok link\n\n> ⚠️ The AI model judged that this source does not appear to concern "
                               "Abigail Võ.\n")
    assert adv.sources_asked_for("Quote the latest note about Abigail", "abigail-vo") == ["s2"]  # s3 is not about her


def test_local_chat_hands_over_the_newest_note(settings, circle, monkeypatch):
    add_notes(circle, "abigail-vo", "Contact note", "Bike chat")
    model = FakeLocal([[chunk("Her latest note [s2] is about bikes.")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(local_llm, "structured", plan())
    s = local(settings, "advisor").with_overrides(local_web="off")
    with TestClient(create_app(settings=s)) as c:
        body = {"messages": [{"role": "user", "content": "What did the most recent note about Abigail Võ say?"}]}
        events = parse_sse(c.post("/api/chat", json=body).text)
    # the note alone: next to her profile the small model ignores it
    assert [e.get("label") for e in events if e["type"] == "tool"] == ["Opening source s2 of Abigail Võ"]
    convo = model.calls[0]["messages"]
    assert [c["function"]["name"] for c in convo[2]["tool_calls"]] == ["get_source"]
    assert "Bike chat in detail." in convo[3]["content"] and '"title": "Bike chat"' in convo[3]["content"]
    assert '"which": "the newest of 2 sources about this person"' in convo[3]["content"]


def test_a_note_question_about_the_person_in_focus(settings, circle, monkeypatch):
    add_notes(circle, "akinaga", "Beer night")
    model = FakeLocal([[chunk("It was about a beer night [s1].")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(local_llm, "structured", plan())
    with TestClient(create_app(settings=local(settings, "advisor").with_overrides(local_web="off"))) as c:
        body = {"messages": [{"role": "user", "content": "Quote his latest note."}], "focus": ["akinaga"]}
        events = parse_sse(c.post("/api/chat", json=body).text)
    assert [e.get("label") for e in events if e["type"] == "tool"] == ["Opening source s1 of Akinaga"]


def test_a_long_source_is_cut_for_the_local_model(settings, circle):
    circle.add_source("akinaga", kind="text", title="Long", summary="Long", markdown="# Long\n\n" + "word " * 2000)
    out = Advisor(circle, None, settings).execute_tool("get_source", {"person": "akinaga", "source_id": "s1"},
                                                       source_cap=1500)
    assert len(out["markdown"]) < 1600 and out["markdown"].endswith("cut to fit the local model)")
