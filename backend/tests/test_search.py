from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shogai.main import create_app
from shogai.store import fold


def note(store, name, markdown, title="Note"):
    slug = store.resolve(name) or store.create(name).slug
    return slug, store.add_source(slug, kind="text", title=title, summary="", markdown=markdown).id


def test_fold_removes_latin_accents_only():
    assert fold("Trương Văn ĐẠT") == "truong van dat"
    assert fold("が\nLine") == "が\nline"


def test_search_notes_ignores_accents_and_case(store):
    slug, sid = note(store, "Ana", "Met Trương Bảo Ngọc and Đạt at the café.")
    for query in ["truong", "TRUONG", "trương", "dat", "Đạt"]:
        hits = store.search_notes(query)
        assert [(h["person"], h["source_id"]) for h in hits] == [(slug, sid)], query
    hit = store.search_notes("bao ngoc")[0]
    assert hit["snippet"] == "Met Trương Bảo Ngọc and Đạt at the café."
    assert [hit["snippet"][s:e] for s, e in hit["ranges"]] == ["Bảo", "Ngọc"]


def test_search_notes_matches_word_starts_and_every_word(store):
    note(store, "Ana", "Nguyễn came by.")
    assert store.search_notes("uyen") == []
    assert len(store.search_notes("nguy")) == 1
    assert store.search_notes("nguyen matcha") == []  # every word must be there


def test_search_notes_ranking(store):
    note(store, "Ana", "Gave Ngọc a book from Bảo.", title="Apart")
    note(store, "Bob", "Trương Bảo Ngọc came over.", title="Phrase")
    assert [h["title"] for h in store.search_notes("bao ngoc")] == ["Phrase", "Apart"]
    note(store, "Cam", "the trường is far", title="School")
    note(store, "Dan", "Trường gọi", title="Other accents")
    note(store, "Eve", "Trương called", title="Name")
    assert [h["title"] for h in store.search_notes("truong")][-1] == "School"  # not capitalized like a name
    assert store.search_notes("Trương")[0]["title"] in {"Name", "Phrase"}
    assert store.search_notes("Trường")[0]["title"] == "Other accents"
    note(store, "Fay", "Anh came", title="Prefix")
    note(store, "Gus", "An came", title="Whole")
    assert [h["title"] for h in store.search_notes("an came")] == ["Whole", "Prefix"]


def test_search_notes_one_hit_per_note_limit_and_people_spread(store):
    note(store, "Ana", "Matcha\nmore matcha\nmatcha again", title="Many")
    assert len(store.search_notes("matcha")) == 1
    for i in range(3):
        note(store, "Ana", f"Matcha latte {i}", title=f"Ana {i}")
    note(store, "Bob", "matcha", title="Bob")
    hits = store.search_notes("matcha", limit=3)
    assert len(hits) == 3 and hits[-1]["person"] == "bob"  # two per person first, then the rest


def test_search_notes_counts_only_what_you_read(store):
    slug = store.create("Ana Lima").slug
    assert store.search_notes("ana") == []  # frontmatter, title and placeholder don't count
    store.add_source(slug, kind="text", title="Tea", summary="", markdown="Likes green tea.")
    assert store.search_notes("ana") == []  # `person: ana-lima` and the Source Log don't either
    store.save_profile(slug, body="# Ana Lima\n\nAna loves tea [s1]")
    store.add_source(slug, kind="text", title="Coffee", summary="",
                     markdown="- **Preferences** · likely — Ana loves [matcha](https://x.y/ana)  ")
    hits = {h["source_id"]: h["snippet"] for h in store.search_notes("ana")}
    assert hits == {None: "Ana loves tea [s1]", "s2": "Preferences · likely — Ana loves matcha"}


def test_search_notes_cuts_lines_so_the_match_shows_early(store):
    note(store, "Ana", "word " * 80 + "Trương here " + "tail " * 40, title="Long")
    note(store, "Bob", "word " * 20 + "Trương at the end", title="Late")
    note(store, "Cam", "Early Trương, then " + "tail " * 60, title="Early")
    hits = {h["title"]: h for h in store.search_notes("truong")}
    long, late, early = hits["Long"], hits["Late"], hits["Early"]
    assert long["snippet"].startswith("…") and long["snippet"].endswith("…") and len(long["snippet"]) <= 162
    assert late["snippet"].startswith("…") and not late["snippet"].endswith("…")
    assert early["snippet"].startswith("Early Trương") and early["snippet"].endswith("…")
    for hit in (long, late, early):
        [(s, e)] = hit["ranges"]
        assert hit["snippet"][s:e] == "Trương" and s <= 32


def test_index_rereads_only_changed_files(store, monkeypatch):
    slug, _ = note(store, "Ana", "Matcha")
    note(store, "Bob", "Tea")
    assert len(store.search_notes("matcha")) == 1
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reads.append(self.name) or real(self, *a, **k))
    assert len(store.search_notes("matcha")) == 1 and reads == []
    path = next((store.person_dir(slug) / "sources").glob("s001-*.md"))
    path.write_text(real(path, encoding="utf-8").replace("Matcha", "Hojicha tea"), encoding="utf-8")
    assert store.search_notes("matcha") == [] and len(store.search_notes("hojicha")) == 1
    assert reads == [path.name]
    store.delete(slug)
    assert store.search_notes("hojicha") == []


def test_advisor_search_folds_accents_and_keeps_its_shape(store):
    slug, _ = note(store, "Ana", "Trương likes hiking.")
    [hit] = store.search("truong hiking")
    assert hit.keys() == {"person", "name", "source_id", "file", "line", "snippet"}
    assert hit["person"] == slug and hit["source_id"] == "s1"


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings=settings)) as c:
        yield c


def test_search_api(client):
    client.post("/api/people", json={"name": "Ana"})
    app_store = client.app.state.store
    note(app_store, "Ana", "Trương gave me matcha.")
    note(app_store, "Ana", "Trương again.")
    body = client.get("/api/search", params={"q": "truong", "limit": 1}).json()
    assert body["query"] == "truong" and len(body["results"]) == 1
    hit = body["results"][0]
    assert {"person", "name", "source_id", "title", "kind", "date", "file", "line", "snippet", "ranges"} <= hit.keys()
    assert client.get("/api/search").json() == {"query": "", "results": []}
    assert client.get("/api/search", params={"q": "x", "limit": 0}).status_code == 422
