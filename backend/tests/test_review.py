"""Review chat: the correction agent's tools, undo, and the streaming route (Gemini faked)."""

import json

import pytest
from fastapi.testclient import TestClient
from google.genai import types

from shogai.corrections import ConflictError, Corrector
from shogai.main import create_app
from shogai.store import InvalidValue, split_frontmatter


def make_person(store):
    person = store.create("Ana Lima", relationship="friend")
    store.add_source(person.slug, kind="image", title="Dating profile of Nhút Nhát", summary="Not about Ana.",
                     markdown="# Dating profile\n\n> ⚠️ Gemini judged that this source does not appear to concern Ana.\n\n"
                              "Age 19.\n")
    store.save_profile(person.slug, body="# Ana Lima\n\n## At a Glance\n\n- Born in 2008 [s1]\n- Likes tea [s1]\n")
    return person.slug


@pytest.fixture
def corrector(store, settings):
    return Corrector(store, None, settings)


def test_replace_in_profile_and_undo(store, corrector):
    slug = make_person(store)
    result, events = corrector.execute(slug, "replace_in_profile", {"old_text": "Born in 2008", "new_text": "Born in 2007"})
    assert result["ok"] and events[0]["type"] == "change"
    change = events[0]["change"]
    assert change["kind"] == "profile" and change["old"] == "Born in 2008" and change["new"] == "Born in 2007"
    assert "Born in 2007 [s1]" in store.get(slug).body
    assert "## Source Log" in store.get(slug).raw  # still generated

    corrector.undo(change["id"])
    assert "Born in 2008 [s1]" in store.get(slug).body


def test_replace_errors_go_back_to_the_model(store, corrector):
    slug = make_person(store)
    missing, events = corrector.execute(slug, "replace_in_profile", {"old_text": "Born in 1999", "new_text": "x"})
    assert "not found" in missing["error"] and events == []
    twice, _ = corrector.execute(slug, "replace_in_profile", {"old_text": "[s1]", "new_text": "[s2]"})
    assert "2 times" in twice["error"]
    log, _ = corrector.execute(slug, "replace_in_profile", {"old_text": "_Managed by Shōgai", "new_text": "x"})
    assert "Source Log" in log["error"]
    broken, _ = corrector.execute(slug, "replace_in_profile", {"old_text": "name: Ana Lima", "new_text": "nom: Ana"})
    assert "name" in broken["error"]


def test_replace_in_source_keeps_id_and_refreshes_log(store, corrector):
    slug = make_person(store)
    warning = "> ⚠️ Gemini judged that this source does not appear to concern Ana.\n\n"
    result, events = corrector.execute(slug, "replace_in_source", {"source_id": "s1", "old_text": warning, "new_text": ""})
    assert result["ok"]
    _, text = store.get_source(slug, "s1")
    assert "does not appear" not in text
    corrector.execute(slug, "replace_in_source",
                      {"source_id": "s1", "old_text": "summary: Not about Ana.", "new_text": "summary: Ana's dating profile."})
    assert "Ana's dating profile." in store.get(slug).raw  # Source Log shows the new summary
    bad, _ = corrector.execute(slug, "replace_in_source", {"source_id": "s1", "old_text": "id: s1", "new_text": "id: s9"})
    assert "id" in bad["error"]
    assert list((store.person_dir(slug) / "history").glob("s1-*.md"))

    # Undo in the wrong order is refused; in the right order it restores the original note.
    with pytest.raises(ConflictError):
        corrector.undo(events[0]["change"]["id"])


def test_undo_order_and_unrelated_profile_writes(store, corrector):
    slug = make_person(store)
    _, first = corrector.execute(slug, "replace_in_profile", {"old_text": "Likes tea", "new_text": "Likes coffee"})
    _, note = corrector.execute(slug, "record_user_note", {"title": "Correction: drink", "text": "Ana prefers coffee."})
    # A new note rewrites the Source Log, but that does not block undoing the profile edit.
    corrector.undo(first[0]["change"]["id"])
    assert "Likes tea" in store.get(slug).body
    assert [r.id for r in store.list_sources(slug)] == ["s1", "s2"]
    corrector.undo(note[0]["change"]["id"])
    assert [r.id for r in store.list_sources(slug)] == ["s1"]


def test_record_note_and_remove_source_with_undo(store, corrector):
    slug = make_person(store)
    result, _ = corrector.execute(slug, "record_user_note", {"title": "Correction: birthday", "text": "Ana was born in 2007."})
    assert result["source_id"] == "s2"
    meta, body = split_frontmatter(store.get_source(slug, "s2")[1])
    assert meta["kind"] == "text" and "born in 2007" in body
    assert "[s2]" in store.get(slug).raw  # listed in the Source Log

    result, events = corrector.execute(slug, "remove_source", {"source_id": "s1"})
    assert result["removed"] == "s1"
    assert [r.id for r in store.list_sources(slug)] == ["s2"]
    corrector.undo(events[0]["change"]["id"])
    assert [r.id for r in store.list_sources(slug)] == ["s1", "s2"]


def test_write_source_rejects_changed_id(store):
    slug = make_person(store)
    _, text = store.get_source(slug, "s1")
    with pytest.raises(InvalidValue):
        store.write_source(slug, "s1", text.replace("id: s1", "id: s4"))


def test_system_prompt_includes_reviewed_sources(store, corrector):
    slug = make_person(store)
    corrector.execute(slug, "record_user_note", {"title": "Note", "text": "Extra."})
    prompt = corrector.system_prompt(slug, ["s1"])
    assert "=== SOURCE s1 (image) ===" in prompt and "does not appear to concern Ana" in prompt
    assert "s2 Note" in prompt  # other sources by title only
    assert "Born in 2008 [s1]" in prompt and "(generated — not shown)" in prompt


class ReviewGem:
    """Round 1: fix the source note; round 2: fix the profile; round 3: answer."""

    configured = True

    def __init__(self):
        self.calls = []

    async def stream(self, *, model, contents, config, thinking=None, task=""):
        self.calls.append((contents, config, task))
        round_no = len(self.calls)

        def reply(part):
            return types.GenerateContentResponse(
                candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])

        async def gen():
            if round_no == 1:
                yield reply(types.Part(function_call=types.FunctionCall(id="c1", name="replace_in_source", args={
                    "source_id": "s1", "old_text": "Age 19.", "new_text": "Age 18 (per the user)."})))
            elif round_no == 2:
                yield reply(types.Part(function_call=types.FunctionCall(id="c2", name="replace_in_profile", args={
                    "old_text": "Born in 2008", "new_text": "Born in 2008, 18 years old"})))
            else:
                yield reply(types.Part(text="Fixed s1 and the profile."))

        return gen()


def test_review_route_streams_changes_and_undo(settings):
    gem = ReviewGem()
    app = create_app(settings=settings, gemini=gem)
    with TestClient(app) as client:
        slug = make_person(app.state.store)
        res = client.post(f"/api/people/{slug}/review", json={
            "messages": [{"role": "user", "content": "She is 18, not 19."}], "sources": ["s1"]})
        assert res.status_code == 200
        events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
        kinds = [e["type"] for e in events]
        assert kinds == ["tool", "change", "tool", "change", "text", "done"]
        changes = [e["change"] for e in events if e["type"] == "change"]
        assert [c["kind"] for c in changes] == ["source", "profile"]
        assert gem.calls[0][2] == "review"
        assert "=== SOURCE s1" in gem.calls[0][1].system_instruction

        person = client.get(f"/api/people/{slug}").json()
        assert "18 years old" in person["body"]

        # Undo the source edit first: the profile edit came later but is in another file.
        assert client.post(f"/api/corrections/{changes[0]['id']}/undo").json()["undone"] is True
        assert "Age 19." in client.get(f"/api/people/{slug}/sources/s1").json()["markdown"]
        client.post(f"/api/corrections/{changes[1]['id']}/undo")
        assert "18 years old" not in client.get(f"/api/people/{slug}").json()["body"]
        assert client.post("/api/corrections/nope/undo").status_code == 404

        assert client.post("/api/people/nobody/review", json={"messages": []}).status_code == 404


def test_tool_chat_last_round_has_tools_off():
    import asyncio

    from shogai.advisor import tool_chat

    class LoopingGem:
        def __init__(self):
            self.configs = []

        async def stream(self, *, model, contents, config, thinking=None, task=""):
            self.configs.append(config)
            off = config.tool_config is not None

            async def gen():
                part = (types.Part(text="Summary.") if off else
                        types.Part(function_call=types.FunctionCall(id="c", name="read_profile", args={})))
                yield types.GenerateContentResponse(
                    candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])

            return gen()

    async def run():
        gem = LoopingGem()
        events = [e async for e in tool_chat(
            gem, model="m", thinking=None, task="t", system="s", declarations=[], max_rounds=2,
            messages=[{"role": "user", "content": "hi"}],
            execute=lambda name, args: ({"ok": True}, []), label=lambda name, args: name)]
        return gem, events

    gem, events = asyncio.run(run())
    assert len(gem.configs) == 3
    assert gem.configs[-1].tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.NONE
    assert [e["type"] for e in events] == ["tool", "tool", "text", "done"]
    assert events[2]["delta"] == "Summary."
