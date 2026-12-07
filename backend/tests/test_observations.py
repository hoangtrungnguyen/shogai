"""Correcting a source note's observations by hand: parsing the section back, writing it, undo, the routes."""

from fastapi.testclient import TestClient

from shogai.analyzers.base import Item, render_source_markdown
from shogai.corrections import Corrector
from shogai.main import create_app
from shogai.observations import ObservationItem, corrected_on, parse_observations, replace_observations
from shogai.schemas import ImageAnalysis, Observation
from shogai.store import Store

OBS = [
    Observation(category="appearance", statement="Wears thin-frame glasses.", evidence="Profile photo.",
                certainty="confirmed"),
    Observation(category="relationship_with_user", statement="Met the user at a wedding.", evidence="Note: 2023-11-18",
                certainty="likely", when="2023-11", sensitive=True),
]


def note_markdown() -> str:
    analysis = ImageAnalysis(title="Messenger profile", summary="A profile screenshot.", about_subject=True,
                             observations=OBS, image_type="screenshot_social", is_portrait=False,
                             visible_text="Bảo Châu; tnbch0322", open_questions=["Which handle is current?"])
    item = Item(id="i1", kind="image", label="shot.png", media="media/shot.png", original="shot.png")
    return render_source_markdown(item, analysis, "Châu")


def test_parse_reads_back_what_the_analyzer_wrote():
    parsed = parse_observations(note_markdown())
    assert [o.model_dump() for o in parsed] == [ObservationItem(**o.model_dump()).model_dump() for o in OBS]
    assert parsed[1].when == "2023-11" and parsed[1].sensitive and parsed[1].category == "relationship_with_user"


def test_parse_keeps_made_up_labels_and_quoted_lists():
    md = (
        "# Note\n\n## Observations\n\n"
        "- **Lifestyle** · confirmed — Is a non-smoker.  \n  _Evidence:_ Tag 'Non-smoker'.\n"
        "- **Work & education** · confirmed — Studied at PTIT.  \n  _Evidence:_ association:\n- PTIT\n\n"
        "## Open questions\n\n- Where?\n"
    )
    parsed = parse_observations(md)
    assert [o.category for o in parsed] == ["Lifestyle", "work_education"]
    assert parsed[1].evidence == "association: - PTIT"
    assert "**Lifestyle** · confirmed" in replace_observations(md, parsed, today="2026-12-07")


def test_replace_edits_only_the_section_and_stamps_it():
    md = note_markdown()
    parsed = parse_observations(md)
    parsed[0] = parsed[0].model_copy(update={"statement": "Wears round glasses.", "certainty": "likely"})
    del parsed[1]
    parsed.append(ObservationItem(category="interests", statement="Reads a lot.\nEspecially novels."))
    out = replace_observations(md, parsed, today="2026-12-07")
    assert out.split("## Observations")[0] == md.split("## Observations")[0]
    assert out.split("## Visible text")[1] == md.split("## Visible text")[1]
    assert "Met the user at a wedding" not in out and "Reads a lot. Especially novels." in out
    assert [o.statement for o in parse_observations(out)] == ["Wears round glasses.", "Reads a lot. Especially novels."]
    assert corrected_on(out) == "2026-12-07" and corrected_on(md) is None

    empty = replace_observations(out, [], today="2026-12-07")
    assert "## Observations" not in empty and "## Visible text" in empty
    back = replace_observations(empty, parsed, today="2026-12-07")
    assert back.index("## Observations") < back.index("## Visible text")
    assert parse_observations(back) == parse_observations(out)


def test_add_section_to_a_note_without_one():
    out = replace_observations("# Plain note\n\nJust text.\n", [ObservationItem(statement="Likes tea.")], today="2026-12-07")
    assert out.startswith("# Plain note\n\nJust text.\n\n## Observations\n\n- **Other** · likely — Likes tea.")


def make_source(store):
    person = store.create("Bảo Châu")
    store.add_source(person.slug, kind="image", title="Messenger profile", summary="A profile.", markdown=note_markdown())
    return person.slug


def test_corrector_records_an_undoable_change(store, settings):
    slug = make_source(store)
    corrector = Corrector(store, None, settings)
    _, before = store.get_source(slug, "s1")
    items = parse_observations(before)
    assert corrector.set_observations(slug, "s1", items) is None  # nothing changed: no write, no change

    items[0].statement = "Wears no glasses."
    change = corrector.set_observations(slug, "s1", items)
    assert change.kind == "source" and change.source_id == "s1"
    assert "thin-frame" in change.old and "Wears no glasses." in change.new and "Corrected" not in change.new
    assert "Wears no glasses." in store.get_source(slug, "s1")[1]
    corrector.undo(change.id)
    assert store.get_source(slug, "s1")[1] == before


def test_observation_routes(settings):
    with TestClient(create_app(settings=settings, gemini=None)) as client:
        slug = make_source(Store(settings.data_dir))

        got = client.get(f"/api/people/{slug}/sources/s1/observations").json()
        assert got["source"]["id"] == "s1" and got["corrected"] is None
        assert [o["statement"] for o in got["observations"]] == [o.statement for o in OBS]

        edited = got["observations"][:1]
        edited[0]["statement"] = "Wears contact lenses."
        put = client.put(f"/api/people/{slug}/sources/s1/observations", json={"observations": edited}).json()
        assert [o["statement"] for o in put["observations"]] == ["Wears contact lenses."]
        assert put["corrected"] and put["change"]["kind"] == "source"

        same = client.put(f"/api/people/{slug}/sources/s1/observations", json={"observations": put["observations"]})
        assert same.json()["change"] is None

        assert client.post(f"/api/corrections/{put['change']['id']}/undo").json()["undone"]
        assert len(client.get(f"/api/people/{slug}/sources/s1/observations").json()["observations"]) == 2

        blank = client.put(f"/api/people/{slug}/sources/s1/observations",
                           json={"observations": [{"statement": "  ", "category": "other"}]})
        assert blank.status_code == 422
        assert client.get(f"/api/people/{slug}/sources/s9/observations").status_code == 404


def test_delete_media_trashes_its_source_and_clears_the_avatar(settings):
    store = Store(settings.data_dir)
    slug = store.create("Bảo Châu").slug
    photo = store.new_media_path(slug, "shot.png")
    photo.write_bytes(b"png")
    other = store.new_media_path(slug, "memo.m4a")
    other.write_bytes(b"m4a")
    rel = f"media/{photo.name}"
    store.add_source(slug, kind="image", title="Messenger profile", summary="A profile.", markdown=note_markdown(), media=rel)
    store.add_source(slug, kind="audio", title="Voice memo", summary="A memo.", markdown="# Memo\n",
                     media=f"media/{other.name}")
    store.save_profile(slug, meta_updates={"avatar": rel})

    with TestClient(create_app(settings=settings, gemini=None)) as client:
        res = client.delete(f"/api/people/{slug}/media/{photo.name}")
        assert res.status_code == 200, res.text
        assert res.json() == {"deleted": photo.name, "sources": ["s1"], "avatar_cleared": True}
        assert [m["name"] for m in client.get(f"/api/people/{slug}/media").json()] == [other.name]
        assert [s["id"] for s in client.get(f"/api/people/{slug}/sources").json()] == ["s2"]
        assert client.delete(f"/api/people/{slug}/media/{photo.name}").status_code == 404
        assert client.delete(f"/api/people/{slug}/media/..%2Fprofile.md").status_code == 404

    person = store.get(slug)
    assert person.avatar is None and "[s1]" not in person.raw  # gone from the Source Log too
    trash = settings.data_dir / ".trash"
    assert list((trash / f"{slug}-media").iterdir())[0].name.endswith(photo.name)
    assert len(list((trash / f"{slug}-sources").iterdir())) == 1
