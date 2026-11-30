"""Follow-ups: check-ins and promises in people/<slug>/follow-ups.md."""

import pytest
from fastapi.testclient import TestClient

from shogai.advisor import Advisor
from shogai.followups import FollowUpError, parse_follow_ups, task_line
from shogai.main import create_app
from shogai.store import HISTORY_DIR, InvalidValue, NotFound, split_frontmatter

HAND_WRITTEN = """# Follow-ups with Linh

Things I owe Linh, and when to see her.

- [ ] 2026-12-05 10:00–10:30 · Check-in: Coffee at The Workshop — ask about the new job
- [x] 2026-11-20 · Check-in: Call after the move
  * [X] 2026-11-02 9h30-10.15 Promised: lend her the tent
- [ ] Promise: introduce her to Bảo
- [ ] 2026-12-10 Send the 80/20 book
- [ ] 2026-02-30 · Check-in: not a real date
- 2026-12-12 · Check-in: a bullet without a checkbox is a note
"""


def test_parse_reads_hand_written_tasks():
    items = parse_follow_ups(HAND_WRITTEN)
    got = [(f.done, f.date, f.start, f.end, f.kind, f.title, f.note, f.line) for f in items]
    assert got == [
        (False, "2026-12-05", "10:00", "10:30", "check-in", "Coffee at The Workshop", "ask about the new job", 5),
        (True, "2026-11-20", None, None, "check-in", "Call after the move", "", 6),
        (True, "2026-11-02", "09:30", "10:15", "promise", "lend her the tent", "", 7),
        (False, None, None, None, "promise", "introduce her to Bảo", "", 8),
        (False, "2026-12-10", None, None, "check-in", "Send the 80/20 book", "", 9),
        # An impossible date stays part of the text.
        (False, None, None, None, "check-in", "2026-02-30 · Check-in: not a real date", "", 10),
    ]


def test_ids_survive_ticking_and_tell_twins_apart():
    first = parse_follow_ups(HAND_WRITTEN)
    ticked = parse_follow_ups(HAND_WRITTEN.replace("- [ ] 2026-12-05", "- [x] 2026-12-05"))
    assert [f.id for f in first] == [f.id for f in ticked]
    assert ticked[0].done and not first[0].done
    twins = parse_follow_ups("- [ ] 2026-12-01 · Promise: call\n- [x] 2026-12-01 · Promise: call\n")
    assert twins[1].id == twins[0].id + "-2"


def test_task_line_round_trips():
    line = task_line(kind="promise", title="  Send the  80/20 —  book\n", day="2026-12-10", start="9:00",
                     end="9:15", note="the\npaperback — not the ebook")
    assert line == "- [ ] 2026-12-10 09:00–09:15 · Promise: Send the 80/20 – book — the paperback — not the ebook"
    (item,) = parse_follow_ups(line)
    assert (item.kind, item.date, item.start, item.end, item.title, item.note) == (
        "promise", "2026-12-10", "09:00", "09:15", "Send the 80/20 – book", "the paperback — not the ebook")
    assert task_line(kind="check-in", title="Call", day="2026-12-01") == "- [ ] 2026-12-01 · Check-in: Call"


@pytest.mark.parametrize("values", [
    {"kind": "meeting"},
    {"title": "   "},
    {"title": "x" * 201},
    {"note": "x" * 2001},
    {"day": "2026-13-01"},
    {"day": ""},
    {"start": "25:00"},
    {"start": "noon"},
    {"start": None, "end": "10:00"},
    {"start": "10:00", "end": "09:30"},
    {"start": "10:00", "end": "10:00"},
])
def test_task_line_refuses_what_it_cannot_write(values):
    args = {"kind": "check-in", "title": "Call", "day": "2026-12-01", "start": None, "end": None, "note": ""}
    with pytest.raises(FollowUpError):
        task_line(**{**args, **values})


def test_store_adds_ticks_and_deletes_keeping_the_rest_of_the_file(store):
    person = store.create("Linh Tran")
    path = store.follow_ups_path(person.slug)
    assert store.list_follow_ups(person.slug) == [] and not path.exists()

    person, first = store.add_follow_up(person.slug, kind="check-in", title="Coffee", day="2026-12-05",
                                        start="10:00", end="10:30", note="ask about the job")
    assert path.read_text(encoding="utf-8") == (
        "# Follow-ups with Linh Tran\n\n- [ ] 2026-12-05 10:00–10:30 · Check-in: Coffee — ask about the job\n")
    assert first.title == "Coffee" and person.follow_ups[0].id == first.id

    # Hand edits around the list are kept; a new task goes right after the last one.
    path.write_text(path.read_text(encoding="utf-8") + "\nNotes: she prefers mornings.\n", encoding="utf-8")
    person, second = store.add_follow_up(person.slug, kind="promise", title="Send the book", day="2026-12-01")
    assert path.read_text(encoding="utf-8").splitlines()[2:] == [
        "- [ ] 2026-12-05 10:00–10:30 · Check-in: Coffee — ask about the job",
        "- [ ] 2026-12-01 · Promise: Send the book",
        "",
        "Notes: she prefers mornings.",
    ]
    # Soonest first.
    assert [f.title for f in person.follow_ups] == ["Send the book", "Coffee"]
    assert person.to_summary()["next_follow_up"]["title"] == "Send the book"
    assert person.to_summary()["open_follow_ups"] == 2

    person = store.set_follow_up_done(person.slug, second.id, True)
    assert "- [x] 2026-12-01 · Promise: Send the book" in path.read_text(encoding="utf-8")
    assert [(f.title, f.done) for f in person.follow_ups] == [("Coffee", False), ("Send the book", True)]

    person = store.delete_follow_up(person.slug, first.id)
    assert "Coffee" not in path.read_text(encoding="utf-8")
    assert "Notes: she prefers mornings." in path.read_text(encoding="utf-8")
    with pytest.raises(NotFound):
        store.delete_follow_up(person.slug, first.id)
    with pytest.raises(InvalidValue):
        store.add_follow_up(person.slug, kind="check-in", title="", day="2026-12-05")


def test_follow_up_mark_follows_the_open_follow_ups(store):
    slug = store.create("Ana Lima").slug
    long_ago = "2020-01-01T00:00:00+00:00"
    store.save_profile(slug, meta_updates={"updated": long_ago}, touch=False, backup=False)

    person, item = store.add_follow_up(slug, kind="promise", title="Lend the tent", day="2026-12-01")
    assert person.properties["follow_up"] is True
    person = store.set_follow_up_done(slug, item.id, True)  # the last open one: the mark goes
    assert person.properties["follow_up"] is False
    person = store.set_follow_up_done(slug, item.id, False)  # reopened: back on the list
    assert person.properties["follow_up"] is True
    person = store.set_follow_up_done(slug, item.id, True)
    assert split_frontmatter(store.profile_path(slug).read_text(encoding="utf-8"))[0]["follow_up"] is False

    # The mark following the list isn't an edit of the profile: no new date, no history versions.
    assert person.updated == long_ago
    assert not list((store.person_dir(slug) / HISTORY_DIR).glob("profile-*.md"))

    # Without open follow-ups the mark is the user's: deleting a done one leaves it alone.
    store.update_properties(slug, {"follow_up": True})
    person = store.delete_follow_up(slug, item.id)
    assert person.properties["follow_up"] is True and person.follow_ups == []


def test_follow_ups_api(settings):
    app = create_app(settings=settings)
    with TestClient(app) as client:
        client.post("/api/people", json={"name": "Linh Tran"})
        base = "/api/people/linh-tran/follow-ups"

        r = client.post(base, json={"kind": "check-in", "title": "Coffee", "date": "2026-12-05", "start": "10:00",
                                    "end": "10:30", "note": "ask about the job"})
        assert r.status_code == 201
        body = r.json()
        assert body["added"] == {"id": body["added"]["id"], "kind": "check-in", "title": "Coffee", "date": "2026-12-05",
                                 "start": "10:00", "end": "10:30", "note": "ask about the job", "done": False}
        assert body["follow_ups"] == [body["added"]] and body["properties"]["follow_up"] is True
        item_id = body["added"]["id"]

        for bad in ({"kind": "meeting"}, {"title": ""}, {"date": "05/12/2026"}, {"start": "10am"},
                    {"start": "10:00", "end": "09:00"}, {"remind": True}):
            payload = {"kind": "promise", "title": "Book", "date": "2026-12-06", **bad}
            assert client.post(base, json=payload).status_code == 422, bad
        assert client.post("/api/people/nobody/follow-ups",
                           json={"kind": "promise", "title": "Book", "date": "2026-12-06"}).status_code == 404

        summary = client.get("/api/people").json()[0]
        assert summary["open_follow_ups"] == 1 and summary["next_follow_up"]["id"] == item_id
        assert "follow_ups" not in summary  # the list itself comes with the person

        r = client.patch(f"{base}/{item_id}", json={"done": True})
        assert r.status_code == 200
        assert r.json()["follow_ups"][0]["done"] is True and r.json()["properties"]["follow_up"] is False
        assert client.patch(f"{base}/{item_id}", json={"done": "soon"}).status_code == 422
        assert client.patch(f"{base}/nope", json={"done": True}).status_code == 404

        r = client.delete(f"{base}/{item_id}")
        assert r.status_code == 200 and r.json()["follow_ups"] == []
        assert client.delete(f"{base}/{item_id}").status_code == 404


def test_advisor_sees_follow_ups(store):
    slug = store.create("Linh Tran").slug
    store.create("Ana Lima")
    _, coffee = store.add_follow_up(slug, kind="check-in", title="Coffee", day="2026-12-05", start="10:00")
    store.add_follow_up(slug, kind="promise", title="Send the book", day="2026-12-10", note="paperback")
    store.set_follow_up_done(slug, coffee.id, True)
    store.add_follow_up(slug, kind="check-in", title="Call", day="2026-12-20")

    advisor = Advisor(store, gem=None, settings=None)
    prompt = advisor.system_prompt([slug])
    assert ("- Linh Tran (id: linh-tran) [follow up] [next: 2026-12-10 · promise: Send the book — paperback; "
            "1 more]\n") in prompt
    assert "- Ana Lima (id: ana-lima)\n" in prompt
    block = ("## Follow-ups (the user's own list: check-ins they scheduled, promises to keep)\n"
             "- [ ] 2026-12-10 · promise: Send the book — paperback\n"
             "- [ ] 2026-12-20 · check-in: Call\n"
             "- [x] 2026-12-05 10:00 · check-in: Coffee")
    assert block in prompt  # the focused profile
    assert block in advisor.execute_tool("get_person_profile", {"person": "Linh"})["profile"]
