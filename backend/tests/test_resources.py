"""Your resources: data/resources/*.md, the [[links]] in their notes, and their routes."""

import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from shogai import local_llm
from shogai.advisor import Advisor
from shogai.main import create_app
from shogai import resources as module
from shogai.resources import Resources, Shelf, excerpt
from shogai.store import InvalidValue, NotFound, Store, split_frontmatter

from test_api import parse_sse
from test_local_lookups import plan
from test_local_provider import FakeLocal, chunk, local

# Invented people only.


@pytest.fixture
def resources(store):
    return Resources(store)


def targets(view):
    """{target as written: "kind/id" it leads to, "?" when several share the name, None when nothing has it}."""
    return {x["target"]: f"{x['to']['kind']}/{x['to']['slug']}" if x["to"] else "?" if x["ambiguous"] else None
            for x in view["links"]}


def test_create_writes_a_markdown_file(store, resources):
    slug = resources.create("  Thiền   và Đời ", "example.org/zen", "# Notes\r\n\r\nCalm **mind**.\n")
    assert slug == "thien-va-doi"
    meta, body = split_frontmatter((store.root / "resources" / f"{slug}.md").read_text(encoding="utf-8"))
    assert meta["name"] == "Thiền và Đời" and meta["url"] == "https://example.org/zen"
    assert meta["created"] and meta["updated"] and body.strip() == "# Notes\n\nCalm **mind**."

    view = resources.view(slug)
    assert view["markdown"] == "# Notes\n\nCalm **mind**." and view["excerpt"] == "Notes Calm mind."
    assert view["links"] == view["backlinks"] == []
    assert resources.create("C++") == "c" and resources.create("C#") == "c-2"  # same id, different names
    assert resources.create("!!!") == "resource"


def test_an_imported_notes_frontmatter_is_kept(store, resources):
    slug = resources.create("Clip", "", "---\ntitle: Old\nsource: https://example.org/a\ntags: [x, y]\n---\nText\n")
    view = resources.view(slug)
    assert view["name"] == "Clip" and view["url"] == "https://example.org/a" and view["markdown"] == "Text"
    resources.update(slug, "Clip", "", "Text 2")  # the link was taken out by hand: it stays out
    meta, _ = split_frontmatter((store.root / "resources" / "clip.md").read_text(encoding="utf-8"))
    assert meta["tags"] == ["x", "y"] and meta["title"] == "Old" and "url" not in meta
    # A note that starts with a rule, or with frontmatter that isn't valid YAML, loses nothing.
    for i, text in enumerate(("---\nJust a line\n---\nrest", "---\na: b: c\n---\nrest")):
        assert resources.view(resources.create(f"Rule {i}", "", text))["markdown"] == text


def test_files_put_in_the_folder_by_hand(store, resources):
    folder = store.root / "resources"
    folder.mkdir()
    (folder / "My Reading List.md").write_text("See [[Titled]]", encoding="utf-8")
    (folder / "b.md").write_text("---\ntitle: Titled\nurl: javascript://x%0aalert(1)\n---\nhi", encoding="utf-8")
    (folder / ".hidden.md").write_text("no", encoding="utf-8")
    assert {r.name: r.url for r in resources.list()} == {"My Reading List": None, "Titled": None}
    assert targets(resources.view("My Reading List")) == {"Titled": "resource/b"}
    for bad in ("../people/x/profile", ".hidden", "", "nope", "a/b"):
        with pytest.raises(NotFound):
            resources.view(bad)


def test_names_and_links_are_checked(resources):
    slug = resources.create("Deep Work")
    for name in ("deep  WORK", "", "   ", "a [b]", "a|b", "x" * 201):
        with pytest.raises(InvalidValue):
            resources.create(name)
    for url in ("ftp://example.org", "https://", "two words"):
        with pytest.raises(InvalidValue):
            resources.create("Other", url)
    with pytest.raises(InvalidValue):
        resources.update(resources.create("Other"), "Deep Work", "", "")
    assert resources.update(slug, "Deep work", "", "") == slug  # its own name in another case is fine


def test_links_lead_to_people_and_resources(store, resources):
    khoa = store.create("Đoàn Minh Khoa", aliases=["Khoa"]).slug
    store.create("Rosalind")
    twins = [store.create("Mai Chi").slug, store.create("Mai Chi").slug]
    resources.create("Rosalind")
    resources.create("C# in Depth")
    resources.create("TCP/IP Guide")
    slug = resources.create("Deep Work", "", "\n".join([
        "[[Đoàn Minh Khoa]] [[khoa|him]] [[doan minh khoa]] [[people/doan-minh-khoa/profile|K]] [[C# in Depth]]",
        "[[TCP/IP Guide]] [[c-in-depth]] [[Rosalind]] [[resources/rosalind|the book]] [[Mai Chi]] [[people/mai-chi-2]]",
        "| a | b |\n|---|---|\n| [[Khoa\\|K]] | [[C# in Depth#Chapter 1]] |",
        "[[Nobody]] `[[In code]]`\n```\n[[In a block]]\n```\n[[After#Part]] [[]] [[ ]]",
    ]))
    assert targets(resources.view(slug)) == {
        "Đoàn Minh Khoa": f"person/{khoa}", "khoa": f"person/{khoa}", "doan minh khoa": f"person/{khoa}",
        "people/doan-minh-khoa/profile": f"person/{khoa}", "C# in Depth": "resource/c-in-depth",
        "TCP/IP Guide": "resource/tcp-ip-guide", "c-in-depth": "resource/c-in-depth",
        "Rosalind": "person/rosalind", "resources/rosalind": "resource/rosalind",  # the person's name comes first
        "Mai Chi": "?", "people/mai-chi-2": f"person/{twins[1]}",
        "Khoa": f"person/{khoa}", "C# in Depth#Chapter 1": "resource/c-in-depth",
        "Nobody": None, "After#Part": None,
    }


def test_accents_tell_names_apart(resources):
    resources.create("Hà")
    resources.create("Hạ")
    view = resources.view(resources.create("Note", "", "[[Hà]] [[hạ]] [[ha]]"))
    assert targets(view)["Hà"] == "resource/ha" and targets(view)["hạ"] == "resource/ha-2"


def test_backlinks_and_rename(store, resources):
    store.create("Focus")
    slug = resources.create("Deep Work", "", "Myself: [[Deep Work]]")
    note = resources.create("Reading", "", "[[deep work]], [[Deep Work#Rules|rules]], [[deep-work]] and `[[Deep Work]]`")
    resources.create("Unrelated", "", "`[[Deep Work]]`")
    assert [b["slug"] for b in resources.view(slug)["backlinks"]] == [note]
    updated = resources.view(note)["updated"]

    resources.update(slug, "Slow Work", "", "Myself: [[Deep Work]]")
    assert resources.view(slug)["markdown"] == "Myself: [[Slow Work]]"
    view = resources.view(note)
    assert view["markdown"] == "[[Slow Work]], [[Slow Work#Rules|rules]], [[deep-work]] and `[[Deep Work]]`"
    assert view["updated"] == updated and [b["slug"] for b in resources.view(slug)["backlinks"]] == [note]
    assert len(list((store.root / "resources" / ".history" / note).glob("*.md"))) == 1

    sharp = resources.create("C#")
    resources.update(note, "Reading", "", "[[Slow Work]], [[Slow Work#Rules|rules]], [[deep-work]] [[C#]] [[C##Part 1]]")
    resources.update(sharp, "C# in Depth", "", "")
    assert resources.view(note)["markdown"].endswith("[[C# in Depth]] [[C# in Depth#Part 1]]")

    # A person already has the new name: the links go by id, so they still lead to the resource.
    resources.update(slug, "Focus", "", "x")
    view = resources.view(note)
    assert view["markdown"].startswith("[[resources/deep-work|Focus]], [[resources/deep-work#Rules|rules]], [[deep-work]]")
    assert set(targets(view).values()) == {f"resource/{slug}", f"resource/{sharp}"}


def test_history_and_trash(store, resources):
    slug = resources.create("Tool", "", "one")
    history = store.root / "resources" / ".history" / slug
    resources.update(slug, "Tool", "", "one")  # unchanged: no new version
    assert not history.exists()
    resources.update(slug, "Tool", "", "two")
    assert [split_frontmatter(p.read_text())[1].strip() for p in history.glob("*.md")] == ["one"]
    moved = resources.delete(slug)
    assert moved.is_file() and store.trash_dir in moved.parents and resources.list() == []


def test_excerpt():
    assert excerpt("## A\n\n- [[people/x|Linh]] likes [tea](https://e.org)\n> `code`") == "A Linh likes tea code"
    assert len(excerpt("word " * 200)) <= 221


def test_routes(settings):
    Store(settings.data_dir).create("Bảo Châu")
    with TestClient(create_app(settings=settings, gemini=None)) as client:
        assert client.get("/api/resources").json() == []
        res = client.post("/api/resources", json={"name": "Deep Work", "markdown": "From [[Bảo Châu]]"})
        assert res.status_code == 201, res.text
        assert res.json()["links"][0]["to"] == {"kind": "person", "slug": "bao-chau", "name": "Bảo Châu"}
        assert client.post("/api/resources", json={"name": "Deep Work"}).status_code == 422
        res = client.put("/api/resources/deep-work", json={"name": "Deep Work", "url": "example.org", "markdown": "x"})
        assert res.json()["url"] == "https://example.org" and res.json()["markdown"] == "x"
        assert [r["slug"] for r in client.get("/api/resources").json()] == ["deep-work"]
        assert client.delete("/api/resources/deep-work").status_code == 200
        assert client.get("/api/resources/deep-work").status_code == 404
        assert client.get("/api/resources/..%2Fpeople").status_code == 404


# ------------------------------------------------------------------ the advisor reads them

@pytest.fixture
def shelf(store, resources):
    """Two people and three resources: Khoa recommended one, and another mentions both."""
    store.create("Đoàn Minh Khoa", aliases=["Khoa"])
    store.create("Rosalind")
    resources.create("Slow Reading", "", "A quiet hobby.")
    resources.create("Deep Work", "https://example.org/dw", "# Why\n\n- **Recommended** by [[Khoa]] in Đà Lạt\n\n"
                                                             "Pairs with [[Slow Reading|reading slowly]] and [[Nobody]].")
    resources.create("C# in Depth", "", "[[Rosalind]] lent it to [[people/doan-minh-khoa]]. `[[Khoa]]`")
    return store


def test_shelf_finds_shows_and_searches(shelf):
    found = Shelf(shelf)
    for ref in ("deep-work", "/resources/deep-work", "[[Deep Work]]", "deep  work", "deep"):
        assert found.find(ref).slug == "deep-work", ref
    assert found.find("/resources/c-in-depth").name == "C# in Depth"
    assert found.find("e") is found.find("") is found.find("Khoa") is None  # several, nothing, a person
    assert found.expand(found.find("deep-work").body).endswith(
        "by [Khoa](/people/doan-minh-khoa) in Đà Lạt\n\nPairs with [reading slowly](/resources/slow-reading) and Nobody.")
    assert "to [Đoàn Minh Khoa](/people/doan-minh-khoa). `[[Khoa]]`" in found.expand(found.find("C# in Depth").body)
    assert dict((r.slug, line) for r, line in found.mentions("doan-minh-khoa")) == {
        "deep-work": "Recommended by Khoa in Đà Lạt", "c-in-depth": "Rosalind lent it to people/doan-minh-khoa. Khoa"}
    hits = found.search("da lat quiet", 5)
    assert [h["resource"] for h in hits] == ["[Deep Work](/resources/deep-work)", "[Slow Reading](/resources/slow-reading)"]
    assert "Recommended by Khoa in Đà Lạt" in hits[0]["snippet"]
    assert found.search("lent", 5, ["rosalind"]) and not found.search("quiet", 5, ["rosalind"])


def test_advisor_sees_the_resources(shelf):
    advisor = Advisor(shelf, gem=None, settings=None)
    prompt = advisor.system_prompt(["rosalind"])
    assert "THE USER'S RESOURCES (3)" in prompt and "- [Slow Reading](/resources/slow-reading) — A quiet hobby." in prompt
    assert "[C# in Depth](/resources/c-in-depth): Rosalind lent it" in prompt.split("=== PROFILE: Rosalind")[1]
    assert "get_resource" in [d.name for d in advisor.declarations()]

    profile = advisor.execute_tool("get_person_profile", {"person": "Khoa"})["profile"]
    assert "- [Deep Work](/resources/deep-work): Recommended by Khoa in Đà Lạt" in profile
    out = advisor.execute_tool("get_resource", {"resource": "Deep Work"})
    assert out["url"] == "https://example.org/dw" and "[Khoa](/people/doan-minh-khoa)" in out["note"]
    assert "Slow Reading" in advisor.execute_tool("get_resource", {"resource": "Dune"})["error"]
    assert advisor.execute_tool("search_notes", {"query": "hobby"})["resources"][0]["snippet"] == "A quiet hobby."
    assert advisor.tool_label("get_resource", {"resource": "/resources/deep-work"}) == "Reading your note on Deep Work"


def test_without_resources_the_advisor_is_as_before(store):
    store.create("Rosalind")
    advisor = Advisor(store, gem=None, settings=None)
    assert "RESOURCES" not in advisor.system_prompt(["rosalind"]).upper()
    assert "get_resource" not in [d.name for d in advisor.declarations()]
    assert advisor.execute_tool("search_notes", {"query": "hobby"}) == {"results": [], "note": "No matches."}


def test_the_local_prompt_stays_within_its_budget(settings, shelf, resources):
    for i in range(80):
        resources.create(f"A resource with quite a long name, number {i}", "", "words " * 200)
    advisor = Advisor(shelf, gem=None, settings=settings)
    prompt = advisor.system_prompt([], local=True)
    assert len(prompt) <= advisor.local_chars(0.55)
    assert "THE USER'S RESOURCES (83)" in prompt and "more: find them with search_notes" in prompt
    assert "words words" not in prompt  # names only


def test_local_chat_opens_the_resource_a_question_names(settings, shelf, monkeypatch):
    model = FakeLocal([[chunk("You like it.")]])
    monkeypatch.setattr(local_llm, "make_client", lambda s: model)
    monkeypatch.setattr(local_llm, "structured", plan())
    s = local(settings, "advisor").with_overrides(local_web="off")
    with TestClient(create_app(settings=s)) as c:
        body = {"messages": [{"role": "user", "content": "What does my note on Deep Work say?"}], "focus": ["rosalind"]}
        events = parse_sse(c.post("/api/chat", json=body).text)
    assert [e["label"] for e in events if e["type"] == "tool"] == ["Reading your note on Deep Work"]
    assert "Đà Lạt" in model.calls[0]["messages"][3]["content"]


# ------------------------------------------------------------------ a PDF or Markdown file

def pdf(*pages: str) -> bytes:
    """A small PDF with a line of text on each page."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        draw = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else ""
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>",
                    f"<< /Length {len(draw)} >>\nstream\n{draw}\nendstream"]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    table = "".join(f"{o:010d} 00000 n \n" for o in offsets)
    end = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>"
    return out + f"{end}\nstartxref\n{len(out)}\n%%EOF\n".encode()


BOOK = pdf("Chapter one is about rest", "", "Walking clears the mind", "Walking needs good shoes")


def test_pdf_file_is_kept_read_and_trashed(store, resources):
    slug = resources.create("Walking", "", "Gift from [[Nobody]]")
    resources.attach(slug, "C:\\books\\On Walking.PDF", io.BytesIO(BOOK))
    folder = store.root / "resources" / "files"
    assert (folder / "walking.pdf").read_bytes() == BOOK
    view = resources.view(slug)
    assert view["markdown"] == "Gift from [[Nobody]]"
    assert view["file"] == {"name": "On Walking.PDF", "kind": "pdf", "size": len(BOOK), "readable": True, "pages": 4,
                            "markdown": None, "cut": False, "links": []}
    assert [r.to_summary()["file"] for r in resources.list()] == [{"name": "On Walking.PDF", "kind": "pdf"}]

    # Saving the note keeps the file, also when an imported note has a `file` of its own.
    resources.update(slug, "On Walking", "", "---\nfile: other.pdf\n---\nNew note")
    assert resources.view(slug)["file"]["name"] == "On Walking.PDF"

    resources.attach(slug, "notes.markdown", io.BytesIO("# Tản bộ\n[[On Walking]]".encode()))  # takes the PDF's place
    assert sorted(p.name for p in folder.iterdir() if p.is_file()) == ["walking.md"]
    assert not list((folder / ".text").iterdir())
    view = resources.view(slug)
    assert view["file"]["markdown"] == "# Tản bộ\n[[On Walking]]"
    assert targets(view["file"]) == {"On Walking": "resource/walking"} and view["links"] == []
    trash = store.trash_dir / "resources" / "files"
    assert [p.read_bytes() for p in trash.iterdir()] == [BOOK]

    resources.detach(slug)
    assert resources.view(slug)["file"] is None and "file" not in resources.list()[0].meta
    with pytest.raises(NotFound):
        resources.detach(slug)
    resources.attach(slug, "a.pdf", io.BytesIO(BOOK))
    resources.delete(slug)
    assert not [p for p in folder.iterdir() if p.is_file()] and len(list(trash.iterdir())) == 3


def test_a_file_that_wont_do_changes_nothing(store, resources, monkeypatch):
    slug = resources.create("Walking")
    resources.attach(slug, "a.pdf", io.BytesIO(BOOK))
    monkeypatch.setitem(module.MAX_FILE_MB, ".md", 0)
    for name, data, why in (("a.docx", b"x", "PDF or a Markdown"), ("", b"x", "PDF or a Markdown"),
                            ("b.pdf", b"<html>", "is not a PDF"), ("b.pdf", b"", "is empty"),
                            ("b.md", b"text", "larger than")):
        with pytest.raises(InvalidValue, match=why):
            resources.attach(slug, name, io.BytesIO(data))
    monkeypatch.setitem(module.MAX_FILE_MB, ".md", 1)
    with pytest.raises(InvalidValue, match="not a text file"):
        resources.attach(slug, "b.md", io.BytesIO(b"a\0b"))
    with pytest.raises(NotFound):
        resources.attach("nope", "a.pdf", io.BytesIO(BOOK))
    assert [p.name for p in (store.root / "resources" / "files").iterdir() if p.is_file()] == ["walking.pdf"]


def test_a_pdf_put_in_the_folder_by_hand_is_read_again_when_it_changes(store, resources, monkeypatch):
    slug = resources.create("Walking")
    folder = store.root / "resources" / "files"
    folder.mkdir()
    (folder / "walking.pdf").write_bytes(BOOK)
    assert resources.file(slug).name == "walking.pdf" and "clears the mind" in resources.file(slug).pages()[2]
    with monkeypatch.context() as m:
        m.setattr(module, "_pdf_text", lambda path: pytest.fail("read twice"))
        assert len(resources.file(slug).pages()) == 4
    (folder / "walking.pdf").write_bytes(pdf("All new"))
    assert resources.file(slug).pages() == ["All new"]
    (folder / "walking.pdf").write_bytes(b"%PDF-1.4 damaged")
    view = resources.view(slug)["file"]
    assert view["readable"] is False and view["pages"] is None
    assert "No text could be read" in resources.file(slug).read()["note"]


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-256"])
def test_a_pdf_with_a_password(store, resources, algorithm):
    """One that only forbids printing or copying opens without its password; one that asks for it isn't read."""
    for asked, readable in (("", True), ("secret", False)):
        writer = PdfWriter(clone_from=io.BytesIO(BOOK))
        writer.encrypt(user_password=asked, owner_password="owner", algorithm=algorithm)
        out = io.BytesIO()
        writer.write(out)
        slug = resources.create(f"Locked {algorithm} {asked}")
        resources.attach(slug, "locked.pdf", io.BytesIO(out.getvalue()))
        assert resources.view(slug)["file"]["readable"] is readable
        assert ("Walking clears the mind" in resources.file(slug).text()) is readable


def test_a_long_markdown_file_is_read_in_parts(store, resources):
    slug = resources.create("Long")
    text = "".join(f"Line {i} of the text\n" for i in range(1000)) + "x" * 7000
    resources.attach(slug, "long.md", io.BytesIO(text.encode()))
    file = resources.file(slug)
    parts = file.pages()
    assert "".join(parts) == text and max(map(len, parts)) <= module.PART_CHARS
    first = file.read(limit=7000)
    assert first["parts"] == len(parts) and first["text"].startswith("[part 1]\nLine 0") and "page=3" in first["more"]
    last = file.read(page=99)
    assert last["text"].startswith(f"[part {len(parts)}]") and "more" not in last


def test_advisor_reads_and_searches_the_file(store, resources):
    store.create("Rosalind")
    slug = resources.create("On Walking", "", "Lent by [[Rosalind]]. Good for the mind.")
    resources.attach(slug, "walking.pdf", io.BytesIO(BOOK))
    advisor = Advisor(store, gem=None, settings=None)
    prompt = advisor.system_prompt([])
    assert "- [On Walking](/resources/on-walking) (PDF) — Lent by Rosalind." in prompt and "its author's words" in prompt

    out = advisor.execute_tool("get_resource", {"resource": "On Walking"})
    assert out["file"]["pages"] == 4 and out["file"]["text"] == (
        "[page 1]\nChapter one is about rest\n\n[page 3]\nWalking clears the mind\n\n[page 4]\nWalking needs good shoes")
    assert out["note"].startswith("Lent by [Rosalind]")
    later = advisor.execute_tool("get_resource", {"resource": "On Walking", "page": 4.0})["file"]
    assert later["text"] == "[page 4]\nWalking needs good shoes"
    assert advisor.tool_label("get_resource", {"resource": "on-walking", "page": "3"}) == "Reading On Walking from page 3"
    assert advisor.tool_label("get_resource", {"resource": "on-walking", "page": "x"}) == "Reading On Walking"

    hits = advisor.execute_tool("search_notes", {"query": "walking mind"})["resources"]
    assert [(h.get("page"), h["snippet"]) for h in hits] == [
        (None, "Lent by Rosalind. Good for the mind."), (3, "Walking clears the mind"), (4, "Walking needs good shoes")]
    # A search within someone's notes leaves out the books they lent.
    hits = advisor.execute_tool("search_notes", {"query": "shoes mind", "people": ["rosalind"]})["resources"]
    assert [h.get("page") for h in hits] == [None]
    # The local model gets no more than its share.
    small = advisor.execute_tool("get_resource", {"resource": "On Walking"}, source_cap=60)
    assert len(small["note"]) < 100 and "Chapter one" in small["file"]["text"]


def test_a_snippet_of_a_long_line_shows_the_word(store, resources):
    slug = resources.create("Essay", "", "words " * 300 + "a pomegranate tree " + "words " * 300)
    assert "pomegranate" in Shelf(store).search("pomegranate", 5)[0]["snippet"]
    resources.attach(slug, "e.md", io.BytesIO(("words " * 300 + "a lighthouse " + "words " * 300).encode()))
    hit = Shelf(store).search("lighthouse", 5)[0]
    assert "lighthouse" in hit["snippet"] and hit["part"] == 1 and hit["file"] == "e.md"


def test_file_routes(settings, store):
    with TestClient(create_app(settings=settings)) as c:
        c.post("/api/resources", json={"name": "On Walking", "markdown": "note"})
        assert c.get("/api/resources/on-walking/file").status_code == 404
        r = c.put("/api/resources/on-walking/file", files={"file": ("Tản bộ.pdf", BOOK, "application/pdf")})
        assert r.status_code == 200 and r.json()["file"]["name"] == "Tản bộ.pdf" and r.json()["markdown"] == "note"
        r = c.get("/api/resources/on-walking/file")
        assert r.content == BOOK and r.headers["content-type"] == "application/pdf"
        assert r.headers["content-disposition"].startswith("inline") and r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "no-store"
        c.put("/api/resources/on-walking/file", files={"file": ("a.md", b"<script>alert(1)</script>", "text/html")})
        assert c.get("/api/resources/on-walking/file").headers["content-type"] == "text/plain; charset=utf-8"
        r = c.put("/api/resources/on-walking/file", files={"file": ("a.exe", b"MZ", "application/pdf")})
        assert r.status_code == 422 and "PDF or a Markdown" in r.json()["detail"]
        assert c.delete("/api/resources/on-walking/file").json()["file"] is None
        assert c.put("/api/resources/nope/file", files={"file": ("a.md", b"x", "text/plain")}).status_code == 404
