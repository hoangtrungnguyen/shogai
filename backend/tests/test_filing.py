"""Profile merging on Local: the app files the observations of source notes itself, with no AI model (filing.py)."""

import pytest

from shogai.analyzers import Item, SubjectContext, render_source_markdown
from shogai.filing import file_sources
from shogai.ingest import IngestPipeline
from shogai.jobs import Job
from shogai.observations import parse_observations, replace_observations
from shogai.schemas import SourceAnalysis, for_org
from shogai.store import split_frontmatter
from shogai.synthesis import apply_update


def obs(statement, category="preferences", certainty="confirmed", **more):
    return {"category": category, "statement": statement, "evidence": "the note says so", "certainty": certainty, **more}


def note(*observations, title="Coffee chat", summary="Ana is a colleague. They get on well.", about=True):
    analysis = SourceAnalysis(title=title, summary=summary, about_subject=about, observations=list(observations))
    return render_source_markdown(Item(id="i", kind="text", label="note"), analysis, "Ana")


def save(store, markdown, kind="text"):
    title = markdown.split("\n", 1)[0].lstrip("# ")
    summary = markdown.split("**Summary.** ", 1)[1].split("\n", 1)[0]
    return store.add_source("ana", kind=kind, title=title, summary=summary, markdown=markdown)


def merge(store, *markdowns, kind="text"):
    """Consume these notes: save them, then merge them into the profile."""
    docs = [(save(store, m, kind), m) for m in markdowns]
    person = store.get("ana")
    update = file_sources(person, docs)
    return apply_update(store, person, update), update


async def rebuild(store, settings):
    job = Job("rebuild", "ana", "Ana", "Rebuild")
    pipeline = IngestPipeline(store, None, settings.with_overrides(provider="local"))
    await pipeline.rebuild(job, "ana")
    assert job.status == "done", job.error
    return store.get("ana").body, job.result["changes"]


@pytest.fixture
def ana(store):
    return store.create("Ana")


def test_a_new_profile_has_every_observation_under_its_heading(store, ana):
    person, update = merge(store, note(
        obs("Joined the company when the user did.", "work_education"),
        obs("Likes milk tea."),
        obs("Is cheerful.", "personality", "likely"),
        obs("Moved to Huế.", "life_events", when="2025-03"),
        obs("The user trusts her.", "relationship_with_user"),
        obs("Rides a red scooter.", "other")))
    assert person.body == """# Ana

> Ana is a colleague. [s1]

## Personality & Temperament

- Is cheerful. (likely) [s1]

## Likes & Dislikes

- Likes milk tea. [s1]

## Work, Education & Expertise

- Joined the company when the user did. [s1]

## Timeline

- **2025-03** — Moved to Huế. [s1]

## Our Relationship

- The user trusts her. [s1]

## Other Notes

- Rides a red scooter. [s1]"""
    assert person.summary == "Ana is a colleague."
    assert update.changes[0].startswith("Filed 6 observations from “Coffee chat” [s1] under ")


def test_what_the_user_wrote_stays_exactly_as_it_was(store, ana):
    mine = ("# Ana\n\nMy own words, no citation.\n\n## Likes & Dislikes\n\n* Tea   \n* Dogs\n\n\n## Packing list\n"
            "1. socks\n2. hat\n\n```\n## not a heading\n```\n\n## Timeline\n\n- **2020** — Met [[Lan]]\n- **2026** — Now")
    store.save_profile("ana", body=mine)
    person, _ = merge(store, note(obs("Likes milk tea."), obs("Moved.", "life_events", when="2025-03")))
    untouched = mine[: mine.index("## Likes")]
    assert person.body.startswith(untouched) and "> " not in untouched  # no portrait forced on a profile with text
    assert mine[mine.index("## Packing list"): mine.index("## Timeline")] in person.body
    assert "* Dogs\n- Likes milk tea. [s1]" in person.body
    assert "- **2020** — Met [[Lan]]\n- **2025-03** — Moved. [s1]\n- **2026** — Now" in person.body


def test_the_same_fact_from_another_note_adds_its_citation(store, ana):
    merge(store, note(obs("Likes milk tea.")))
    person, update = merge(store, note(obs("likes milk tea", certainty="likely"), title="Again"))
    assert person.body.count("ilk tea") == 1 and "- Likes milk tea. [s1, s2]" in person.body
    assert update.changes == ["Filed 1 observation from “Again” [s2] under Likes & Dislikes"]


def test_what_is_about_the_user_is_not_filed_as_the_persons_own(store, ana):
    person, _ = merge(store, note(obs("The user likes tea.")))  # small models mix the two up
    assert "## Our Relationship\n\n- The user likes tea. [s1]" in person.body and "Likes & Dislikes" not in person.body


def test_a_guess_about_something_sensitive_is_left_out(store, ana):
    person, _ = merge(store, note(obs("Is religious.", "values", "likely", sensitive=True),
                                  obs("Has asthma.", "health_wellbeing", sensitive=True)))
    assert "religious" not in person.body and "## Health & Wellbeing\n\n- Has asthma. [s1]" in person.body


def test_a_note_with_nothing_to_file_leaves_the_profile_empty(store, ana):
    before = store.get("ana").body
    person, update = merge(store, note(about=False, summary="A recipe for soup."))
    assert person.body == before and person.summary == ""
    assert update.changes == ["Nothing new: the profile already has every source"]


def test_photos_and_papers_get_their_own_bullets(store, ana):
    photo = note(title="Coffee by the river") + (
        "\n## Photo details\n\n- **Taken:** 2024-03-12 14:05 (Tuesday, UTC+07:00)\n"
        "- **Place:** Quận Một, Vietnam · [map](https://maps.example/?q=1,2)\n- **Device:** Apple iPhone 15 Pro\n")
    paper = note(title="Sleep and mood", summary="Short sleep lowers mood.") + (
        "\n## Fact-check\n\n**Applicability to Ana.** Weak: students only.\n\n**Overall.** Well supported.\n")
    merge(store, photo, kind="image")
    person, _ = merge(store, paper, kind="academic")
    assert ("- **2024-03-12 14:05** · Quận Một, Vietnam — Coffee by the river [s1] "
            "([map](https://maps.example/?q=1,2), Apple iPhone 15 Pro)") in person.body
    assert ("## Research & Evidence\n\n- **Sleep and mood** — Short sleep lowers mood. Well supported. "
            "Weak: students only. [s2]") in person.body


async def test_rebuild_repairs_a_merge_that_failed_and_then_changes_nothing(store, settings, ana):
    save(store, note(obs("Likes milk tea.")))  # saved, but the merge failed: the profile is still empty
    body, changes = await rebuild(store, settings)
    assert "- Likes milk tea. [s1]" in body and changes[0].startswith("Filed 1 observation")
    assert await rebuild(store, settings) == (body, ["Nothing new: the profile already has every source"])


async def test_rebuild_leaves_what_gemini_wrote_from_a_note_alone(store, settings, ana):
    save(store, note(obs("Likes milk tea."), obs("Joined in June.", "work_education")))
    gemini = "# Ana\n\n> A colleague [s1].\n\n## Likes & Dislikes\n\n- **Drinks:** milk tea, any time [s1]"
    store.save_profile("ana", body=gemini)
    assert (await rebuild(store, settings))[0] == gemini


async def test_rebuild_drops_a_deleted_note_and_takes_corrections(store, settings, ana):
    merge(store, note(obs("Likes milk tea."), obs("Likes dogs.")), note(obs("Likes cats."), title="Cats"))
    store.trash_source("ana", "s2")
    record, raw = store.get_source("ana", "s1")
    fixed = [o.model_copy(update={"statement": "Likes green tea."}) if "tea" in o.statement else o
             for o in parse_observations(raw)]
    store.write_source("ana", record.id, replace_observations(raw, fixed))
    body, changes = await rebuild(store, settings)
    assert "- Likes green tea. [s1]\n- Likes dogs. [s1]" in body
    assert "milk tea" not in body and "cats" not in body
    assert changes[0] == "Took out 4 lines that came from notes you deleted or corrected"
    assert (await rebuild(store, settings))[0] == body


def test_a_new_note_never_takes_the_number_of_a_deleted_one_still_cited(store, ana):
    merge(store, note(obs("Runs.")), note(obs("Likes milk tea."), title="Tea"))
    store.trash_source("ana", "s2")
    person, _ = merge(store, note(obs("Hates tea."), title="The truth"))
    assert "- Runs. [s1]\n- Likes milk tea. [s2]\n- Hates tea. [s3]" in person.body
    store.trash_source("ana", "s3")
    store.save_profile("ana", body="# Ana\n\n- Runs. [s1]")
    assert save(store, note(obs("Swims."))).id == "s2"  # nothing cites a deleted note any more


def test_an_organization_has_its_own_headings(store):
    store.orgs.create("Harbor Labs")
    analysis = for_org(SourceAnalysis).model_validate({
        "title": "First visit", "summary": "Harbor Labs makes software for harbours.", "about_subject": True,
        "observations": [
            obs("Makes software for harbours.", "products_services"),
            obs("An Phạm leads design.", "people_roles"),
            obs("Decides slowly.", "culture", "likely"),
            obs("The office opens at nine.", "contact"),
            obs("Opened a second office.", "milestones", when="2025-03"),
            obs("Is the user's first client.", "relationship_with_user"),
            obs("The user enjoyed the visit.", "culture"),
            obs("Has a red door.", "other")]})
    markdown = render_source_markdown(Item(id="i", kind="text", label="note"), analysis, "Harbor Labs")
    record = store.orgs.add_source("harbor-labs", kind="text", title=analysis.title, summary=analysis.summary,
                                   markdown=markdown)
    org = store.orgs.get("harbor-labs")
    assert apply_update(store.orgs, org, file_sources(org, [(record, markdown)])).body == """# Harbor Labs

> Harbor Labs makes software for harbours. [s1]

## What It Does

- Makes software for harbours. [s1]

## People

- An Phạm leads design. [s1]

## Culture & Ways of Working

- Decides slowly. (likely) [s1]

## Contact & Practical Details

- The office opens at nine. [s1]

## Timeline

- **2025-03** — Opened a second office. [s1]

## You and Harbor Labs

- Is the user's first client. [s1]
- The user enjoyed the visit. [s1]

## Other Notes

- Has a red door. [s1]"""
