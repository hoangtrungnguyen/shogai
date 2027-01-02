"""Sorting a folder of loose files into people (shogai.organize): only what a file itself shows is kept."""

import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from shogai import organize as org
from shogai.datafolder import DataFolderError, cli, find_data
from shogai.main import create_app
from shogai.organize import Entry, OrganizeError, PlannedPerson, check, file_person, make_plan, organize, words
from shogai.schemas import FiledUnder, FolderPerson, FolderSorting


def plan_of(files: dict[str, str], known=(), people=None, heads=None):
    """The checked plan when the model says each path is about that name."""
    entries = [Entry(path, 1, (heads or {}).get(path, "")) for path in files]
    plan = check(entries, [(e, files[e.path], "") for e in entries], people or {}, list(known))
    return {p.name: p.files for p in plan.people}, {o.path: o.reason for o in plan.left_out}, plan


class FakeGem:
    """Answers with the name it has for a path, and remembers what it was asked."""

    configured = True

    def __init__(self, names: dict[str, str], people: list[FolderPerson] = ()):
        self.names, self.people, self.prompts = names, list(people), []

    async def generate_structured(self, *, contents, **kwargs):
        self.prompts.append(contents)
        files = re.findall(r"^=== FILE (\d+) \| (.*) ===$", contents, re.M)
        return FolderSorting(people=self.people, files=[
            FiledUnder(file=int(i), person=self.names.get(path, "")) for i, path in files]), None


# ---------------------------------------------------------------- whom it is about
def test_one_folder_per_person_whatever_the_spelling():
    people, left, _ = plan_of({
        "Stuff/Nguyễn Lan Anh/trip.jpg": "Nguyễn Lan Anh",
        "Stuff/nguyen-lan-anh cv.pdf": "nguyen-lan-anh",
        "Stuff/photos/LanAnh2023.jpg": "Lan Anh",
    })
    assert list(people) == ["Nguyễn Lan Anh"] and len(people["Nguyễn Lan Anh"]) == 3
    assert left == {}


def test_a_name_the_file_does_not_show_is_left_out():
    people, left, _ = plan_of({"Stuff/IMG_2041.jpg": "Minh Trần", "Stuff/Minh Trần/a.jpg": "Minh Trần",
                               "Stuff/lan-anh.jpg": "Nguyễn Lan Anh"})
    assert people == {"Minh Trần": ["Stuff/Minh Trần/a.jpg"]}
    assert "name Minh Trần" in left["Stuff/IMG_2041.jpg"]
    assert "spells out" in left["Stuff/lan-anh.jpg"]  # nobody wrote "Nguyễn"


def test_ambiguous_names_are_left_out():
    people, left, _ = plan_of({
        "S/Nguyễn Lan/a.jpg": "Nguyễn Lan", "S/Trần Lan/b.jpg": "Trần Lan", "S/lan.jpg": "Lan",
        "S/Hà/c.jpg": "Hà", "S/Hạ/d.jpg": "Hạ", "S/ha.jpg": "ha",
        "S/Nguyễn Lan/with Trần Lan.jpg": "Nguyễn Lan",
    })
    assert people == {"Nguyễn Lan": ["S/Nguyễn Lan/a.jpg"], "Trần Lan": ["S/Trần Lan/b.jpg"],
                      "Hà": ["S/Hà/c.jpg"], "Hạ": ["S/Hạ/d.jpg"]}
    assert set(left) == {"S/lan.jpg", "S/ha.jpg", "S/Nguyễn Lan/with Trần Lan.jpg"}
    assert "Nguyễn Lan or Trần Lan" in left["S/Nguyễn Lan/with Trần Lan.jpg"]


def test_one_word_is_not_enough_for_a_longer_name():
    people, left, _ = plan_of({"S/Trần Minh/a.jpg": "Trần Minh", "S/minh.jpg": "Trần Minh", "S/Minh/b.jpg": "Minh"})
    assert people == {"Trần Minh": ["S/Trần Minh/a.jpg"]}
    assert set(left) == {"S/minh.jpg", "S/Minh/b.jpg"}


def test_names_do_not_run_across_folders_and_the_path_outweighs_the_text():
    people, left, _ = plan_of(
        {"S/Lan/Anh.jpg": "Lan Anh", "S/Lan Anh/x.jpg": "Lan Anh", "S/Minh Trần/note.txt": "Lan Anh",
         "S/Minh Trần/y.jpg": "Minh Trần", "S/dinner.txt": "Lan Anh"},
        heads={"S/Minh Trần/note.txt": "Lan Anh said hi", "S/dinner.txt": "Lan Anh likes phở. Minh Trần was there."})
    assert people == {"Lan Anh": ["S/Lan Anh/x.jpg", "S/dinner.txt"], "Minh Trần": ["S/Minh Trần/y.jpg"]}
    assert set(left) == {"S/Lan/Anh.jpg", "S/Minh Trần/note.txt"}


def test_scripts_without_spaces():
    people, left, _ = plan_of({"S/田中太郎のメモ.txt": "田中太郎", "S/田中.jpg": "田中"})
    assert people == {"田中太郎": ["S/田中太郎のメモ.txt"]}
    assert "could be 田中太郎" in left["S/田中.jpg"]
    assert [w.folded for w in words("Đạt_2023")] == ["dat", "2023"]


def test_relationship_and_nicknames_must_be_written_somewhere():
    files = {"S/Đồng nghiệp/Minh Trần/note.txt": "Minh Trần"}
    heads = {"S/Đồng nghiệp/Minh Trần/note.txt": "Minh Trần, aka Bin, joined in May"}
    _, _, plan = plan_of(files, heads=heads, people={"Minh Trần": ("Đồng nghiệp", ["Bin", "Minh", "Mimi"])})
    assert (plan.people[0].relationship, plan.people[0].aliases) == ("Đồng nghiệp", ["Bin"])
    _, _, plan = plan_of(files, heads=heads, people={"Minh Trần": ("best friend", [])})
    assert plan.people[0].relationship == ""


def test_nothing_is_taken_from_a_file_that_is_left_out():
    files = {"S/Trần Minh cv.pdf": "Trần Minh", "S/dinner.txt": "Trần Minh"}
    _, left, plan = plan_of(files, heads={"S/dinner.txt": "Minh, my manager"}, people={"Trần Minh": ("manager", [])})
    assert "S/dinner.txt" in left and plan.people[0].relationship == ""


def test_the_family_name_may_come_last():
    people, left, _ = plan_of({"S/Trần Minh cv.pdf": "Trần Minh", "S/minh tran 1on1.txt": "Trần Minh"})
    assert people == {"Trần Minh": ["S/Trần Minh cv.pdf", "S/minh tran 1on1.txt"]}
    people, left, _ = plan_of({"S/Lan Anh.jpg": "Lan Anh", "S/Anh Lan.jpg": "Anh Lan", "S/anh-lan.jpg": "Lan Anh"})
    assert people == {"Lan Anh": ["S/Lan Anh.jpg"], "Anh Lan": ["S/Anh Lan.jpg"]}
    assert set(left) == {"S/anh-lan.jpg"}


def test_people_already_there_get_their_own_folder(store):
    lan = store.create("Nguyễn Lan Anh", "friend", ["Bống"])
    store.create("Phạm Hoa")
    store.create("Phạm Hoa")
    people, left, plan = plan_of({"S/Lan Anh/a.jpg": "Nguyễn Lan Anh", "S/bong.jpg": "Bống", "S/Phạm Hoa.jpg": "Phạm Hoa"},
                                 known=store.list_people(), people={"Nguyễn Lan Anh": ("S", ["x"])})
    assert people == {"Nguyễn Lan Anh": ["S/Lan Anh/a.jpg", "S/bong.jpg"]}
    assert (plan.people[0].slug, plan.people[0].relationship) == (lan.slug, "friend")
    assert "several people" in left["S/Phạm Hoa.jpg"]


# ------------------------------------------------------------------- asking the model
async def test_plan_asks_in_batches_and_leaves_out_what_is_unreadable_or_unplaced(settings, monkeypatch):
    monkeypatch.setattr(org, "BATCH_FILES", 2)
    gem = FakeGem({"S/Lan Anh/1.jpg": "Lan Anh", "S/Lan Anh/2.jpg": "Lan Anh", "S/Lan Anh/3.txt": "Lan Anh"},
                  [FolderPerson(name="Lan Anh")])
    entries = [Entry("S/Lan Anh/1.jpg"), Entry("S/Lan Anh/2.jpg"), Entry("S/Lan Anh/3.txt", 9, "likes tea"),
               Entry("S/taxes.pdf"), Entry("S/old.docx"), Entry("S/empty.txt", 0)]
    plan = await make_plan(gem, settings, entries)
    assert [(p.name, len(p.files)) for p in plan.people] == [("Lan Anh", 3)]
    assert [(o.path, o.reason) for o in plan.left_out] == [
        ("S/empty.txt", "the file is empty"), ("S/old.docx", "Shōgai can't read this type of file"),
        ("S/taxes.pdf", "it doesn't say whom it is about")]
    assert len(gem.prompts) == 2 and "KNOWN: Lan Anh" in gem.prompts[1]  # later batches reuse the spelling
    assert "likes tea" in gem.prompts[1] and "old.docx" not in "".join(gem.prompts)


async def test_a_file_given_to_two_people_or_forgotten_is_left_out(settings):
    class Gem:
        async def generate_structured(self, **kwargs):
            return FolderSorting(files=[FiledUnder(file=1, person="Lan Anh"), FiledUnder(file=1, person="Minh"),
                                        FiledUnder(file=9, person="Minh")]), None

    plan = await make_plan(Gem(), settings, [Entry("S/Lan Anh Minh.jpg"), Entry("S/Minh.jpg")])
    assert plan.people == []
    assert [o.reason for o in plan.left_out] == ["it is about more than one person", "the AI model did not place it"]


async def test_a_shogai_data_folder_is_not_sorted(settings):
    for path in ("data/people/lan/profile.md", "data/orgs/acme/profile.md", "repo/data/people/lan/profile.md"):
        with pytest.raises(OrganizeError, match="already in Shōgai's format"):
            await make_plan(FakeGem({}), settings, [Entry(path)])


async def test_a_data_folder_in_the_picked_one_is_not_read(settings):
    """Change folder… makes one, "Shogai", in a folder that holds other things."""
    gem = FakeGem({"S/Lan Anh/a.txt": "Lan Anh"})
    seen = []
    ask = gem.generate_structured

    async def spy(**kwargs):
        seen.append(kwargs["contents"])
        return await ask(**kwargs)

    gem.generate_structured = spy
    inside = ["S/Shogai/people/mai/profile.md", "S/Shogai/people/mai/media/Lan Anh.jpg", "S/Shogai/logs/usage.csv",
              "S/Shogai/old/people/mai/profile.md"]
    plan = await make_plan(gem, settings, [Entry("S/Lan Anh/a.txt", 3, "tea"), Entry("S/Shogai notes.txt", 3, "x"),
                                           *(Entry(p, 9, "Lan Anh, secret") for p in inside)])
    assert [(p.name, p.files) for p in plan.people] == [("Lan Anh", ["S/Lan Anh/a.txt"])]
    assert [o.path for o in plan.left_out] == ["S/Shogai notes.txt"]  # beside it, not in it
    assert [(o.path, o.reason) for o in plan.skipped] == [("S/Shogai", "a Shōgai data folder (4 files)")]
    assert "S/Shogai: a Shōgai data folder" in org.describe(plan)
    assert len(seen) == 1 and "secret" not in seen[0] and "mai" not in seen[0]  # nothing of it goes to the model


async def test_local_notes_are_sorted_by_the_local_model(settings, monkeypatch):
    asked = []

    async def structured(_settings, *, prompt, **kwargs):
        asked.append(prompt)
        return FolderSorting(files=[FiledUnder(file=1, person="Lan Anh")])

    monkeypatch.setattr(org.local_llm, "structured", structured)
    local = settings.with_overrides(provider="local", offline=True)
    plan = await make_plan(None, local, [Entry("S/Lan Anh.txt", 5, "x" * 2000)])
    assert plan.people[0].name == "Lan Anh"
    assert len(asked) == 1 and "x" * 601 not in asked[0]


# ------------------------------------------------------------------------- folders
def test_files_notes_and_contact_details_go_in_place(store, tmp_path):
    a, b, c, photo = (tmp_path / n for n in ("a", "b", "c", "photo"))
    a.write_text("---\nphone: 0901 234 567\n---\nLan Anh likes tea\nemail: lan@example.com", encoding="utf-8")
    b.write_text("phone: 0901234567\nemail: other@example.com", encoding="utf-8")
    c.write_bytes(a.read_bytes())
    photo.write_bytes(b"\xff\xd8 photo")
    planned = PlannedPerson("Lan Anh", "friend", ["Bống"])
    done = file_person(store, planned, [("S/Lan Anh/tea.md", a), ("S/lan anh.txt", b), ("S/copy of tea.md", c),
                                        ("S/Lan Anh/IMG_1.JPG", photo)])
    person = store.get(done.slug)
    assert (done.added, done.duplicates, person.name, person.relationship, person.aliases) == (
        3, 1, "Lan Anh", "friend", ["Bống"])
    assert person.properties["phone"] == "0901 234 567"
    assert person.properties["email"] is None  # the notes disagree
    assert {m["name"].split("-", 3)[-1] for m in store.list_media(done.slug)} == {"tea.md", "lan-anh.txt", "img-1.jpg"}
    sources = store.list_sources(done.slug)
    assert [(s.title, s.original) for s in sources] == [("tea", "S/Lan Anh/tea.md"), ("lan anh", "S/lan anh.txt")]
    assert "Lan Anh likes tea" in store.get_source(done.slug, "s1")[1]
    assert "[s2]" in person.raw and person.references == []
    assert store.search_notes("likes tea", 5)

    again = file_person(store, PlannedPerson("Lan Anh", slug=done.slug), [("S/Lan Anh/tea.md", a)])
    assert (again.added, again.duplicates) == (0, 1)


def messy(tmp_path):
    folder = tmp_path / "Old stuff"
    (folder / "Friends" / "Lan Anh").mkdir(parents=True)
    (folder / ".git").mkdir()
    (folder / ".git" / "Lan Anh.txt").write_text("hidden")
    (folder / "Friends" / "Lan Anh" / "IMG_1.jpg").write_bytes(b"jpg")
    (folder / "lan-anh.txt").write_text("Lan Anh moved to Huế", encoding="utf-8")
    (folder / "budget.csv").write_text("a,b")
    (folder / "link.txt").symlink_to(folder / "lan-anh.txt")
    gem = FakeGem({"Old stuff/Friends/Lan Anh/IMG_1.jpg": "Lan Anh", "Old stuff/lan-anh.txt": "Lan Anh"},
                  [FolderPerson(name="Lan Anh", relationship="Friends")])
    return folder, gem


def test_organize_makes_a_data_folder_and_leaves_the_original_alone(settings, tmp_path, capsys):
    folder, gem = messy(tmp_path)
    before = sorted((str(p), p.stat().st_mtime_ns) for p in folder.rglob("*"))
    out = tmp_path / "sorted"
    assert organize(settings, folder, out, dry_run=True, gem=gem) == 0
    assert not out.exists()
    assert organize(settings, folder, out, yes=True, gem=gem) == 0
    assert find_data(out) == out  # what `import` takes
    assert [p.name for p in (out / "people").iterdir()] == ["lan-anh"]
    person = org.Store(out).get("lan-anh")
    assert (person.relationship, person.source_count, len(org.Store(out).list_media("lan-anh"))) == ("Friends", 1, 2)
    report = (out / org.REPORT_FILE).read_text(encoding="utf-8")
    assert "budget.csv: it doesn't say whom it is about" in report and ".git" not in report
    assert sorted((str(p), p.stat().st_mtime_ns) for p in folder.rglob("*")) == before
    assert [p.name for p in tmp_path.iterdir() if "organizing" in p.name] == []
    assert "Created 1 person with 2 files" in capsys.readouterr().out


def test_organize_asks_first_and_refuses_folders_it_would_mix_up(settings, tmp_path, monkeypatch):
    folder, gem = messy(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert organize(settings, folder, tmp_path / "out", gem=gem) == 1
    assert not (tmp_path / "out").exists()
    for out in (folder, folder / "out", tmp_path):
        with pytest.raises(DataFolderError):
            organize(settings, folder, out, yes=True, gem=gem)


def test_a_failed_copy_leaves_nothing_behind(settings, tmp_path, monkeypatch):
    folder, gem = messy(tmp_path)

    def fail(*_):
        raise OSError("disk")

    monkeypatch.setattr(org.shutil, "copyfile", fail)
    with pytest.raises(OSError):
        organize(settings, folder, tmp_path / "out", yes=True, gem=gem)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Old stuff"]


def test_the_command_follows_the_models_page(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    (data / "settings").mkdir(parents=True)
    from shogai.model_choices import CHOICES_FILE, ModelChoices
    ModelChoices(data / CHOICES_FILE).update({"text": "local"})
    monkeypatch.setenv("SHOGAI_DATA_DIR", str(data))
    seen = []
    monkeypatch.setattr(org, "organize", lambda settings, *a, **k: seen.append(settings.uses_local("text")) or 0)
    assert cli(["organize", str(tmp_path), str(tmp_path / "out")]) == 0
    assert seen == [True]


# ----------------------------------------------------------------------------- API
def test_api_plans_then_files(settings):
    gem = FakeGem({"S/Lan Anh/a.txt": "Lan Anh", "S/Lan Anh/b.jpg": "Lan Anh"})
    with TestClient(create_app(settings, gemini=gem)) as client:
        body = {"files": [{"path": "S/Lan Anh/a.txt", "size": 3, "head": "tea"},
                          {"path": "S/Lan Anh/b.jpg", "size": 3}, {"path": "S/c.jpg", "size": 3}]}
        plan = client.post("/api/organize/plan", json=body).json()
        assert client.get("/api/people").json() == []  # nothing yet
        assert [p["name"] for p in plan["people"]] == ["Lan Anh"] and plan["people"][0]["slug"] is None
        assert [o["path"] for o in plan["left_out"]] == ["S/c.jpg"]

        def send(slug, *files):
            return client.post("/api/organize/person", data={
                "name": "Lan Anh", "slug": slug, "paths": json.dumps([path for path, _ in files]),
            }, files=[("files", (path.rsplit("/", 1)[-1], data)) for path, data in files])

        first = send("", ("S/Lan Anh/a.txt", b"tea"))
        assert first.status_code == 201
        slug = first.json()["slug"]
        assert send(slug, ("S/Lan Anh/b.jpg", b"jpg"), ("S/Lan Anh/a2.txt", b"tea")).json()["duplicates"] == 1
        assert [p["source_count"] for p in client.get("/api/people").json()] == [1]
        assert len(client.get(f"/api/people/{slug}/media").json()) == 2
        assert send(slug, ("S/x.docx", b"no")).status_code == 400
        assert send("nobody", ("S/x.jpg", b"no")).status_code == 404
        assert client.post("/api/organize/person", data={"name": "X", "paths": "[]"},
                           files=[("files", ("a.jpg", b"x"))]).status_code == 400
        assert [p["slug"] for p in client.get("/api/people").json()] == [slug]


def test_the_app_hears_that_files_are_being_added(settings, monkeypatch):
    """desktop/src/main.rs does not change or import the data folder while /api/health says `busy`."""
    from shogai.jobs import Adding
    gem = FakeGem({"S/Lan Anh/a.txt": "Lan Anh"})
    with TestClient(create_app(settings, gemini=gem)) as client:
        def busy():
            reply = client.get("/api/health")
            assert ('"busy":true' in reply.text) is reply.json()["busy"]  # the app looks for these very characters
            return reply.json()["busy"]

        during, ask = [], gem.generate_structured

        async def watch(**kwargs):
            during.append(client.app.state.adding.active)
            return await ask(**kwargs)

        gem.generate_structured = watch
        assert not busy()
        client.post("/api/organize/plan", json={"files": [{"path": "S/Lan Anh/a.txt", "size": 3, "head": "tea"}]})
        assert during == [True] and not busy()  # a plan adds nothing, so it is over at once

        def add():
            return client.post("/api/organize/person", data={"name": "Lan Anh", "paths": '["S/Lan Anh/a.txt"]'},
                               files=[("files", ("a.txt", b"tea"))]).status_code

        assert add() == 201 and busy()  # the next person's files may follow
        client.app.state.adding.until = 0
        assert not busy()
        monkeypatch.setattr(Adding, "LINGER", 0.0)
        assert add() == 201 and not busy()


def test_api_needs_a_model_and_reports_its_errors(settings):
    class Broken:
        configured = True

        async def generate_structured(self, **kwargs):
            raise RuntimeError("quota")

    body = {"files": [{"path": "S/a.jpg", "size": 1}]}
    with TestClient(create_app(settings, gemini=Broken())) as client:
        assert client.post("/api/organize/plan", json=body).status_code == 502
        shogai = {"files": [{"path": "data/people/lan/profile.md", "size": 1}]}
        assert client.post("/api/organize/plan", json=shogai).status_code == 400
    with TestClient(create_app(settings.with_overrides(gemini_api_key=None))) as client:
        assert client.post("/api/organize/plan", json=body).status_code == 503


def test_a_big_folder_is_checked_quickly():
    text = " ".join(f"word{i} chữ" for i in range(200))
    names = [f"Người Số {chr(97 + i % 26)}{chr(97 + i // 26)}" for i in range(200)]
    entries = [Entry(f"S/{names[i % 200]}/{i}.txt", 1, text) if i % 2 else Entry(f"S/{i}.txt", 1, f"{text} {names[i % 200]}")
               for i in range(3000)]
    started = time.monotonic()
    plan = check(entries, [(e, names[i % 200], "") for i, e in enumerate(entries)], {}, [])
    assert sum(len(p.files) for p in plan.people) == 3000
    assert time.monotonic() - started < 20
