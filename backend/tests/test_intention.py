"""The user's intention for a relationship: intention.md, its route, and what the advisor sees of it."""

from fastapi.testclient import TestClient

from shogai.advisor import Advisor
from shogai.main import create_app
from shogai.store import HISTORY_DIR, INTENTION_FILE, Store, split_frontmatter

INTENTION = "# Become close friends\n\nInvite her to the book club's next trip.\n"


def test_set_read_replace_and_clear(store):
    slug = store.create("Bảo Châu").slug
    assert store.get(slug).intention == "" and store.get(slug).to_dict()["intention_updated"] is None

    person = store.set_intention(slug, INTENTION + "\r\n")
    assert person.intention == INTENTION.strip() and person.intention_updated
    meta, body = split_frontmatter(store.intention_path(slug).read_text(encoding="utf-8"))
    assert meta["updated"] == person.intention_updated and body.strip() == INTENTION.strip()
    assert "Become close friends" not in person.raw  # profile.md is untouched

    history = store.person_dir(slug) / HISTORY_DIR
    store.set_intention(slug, INTENTION)  # unchanged: no new version
    assert not list(history.glob("intention-*.md"))
    store.set_intention(slug, "Stay in touch twice a year.")
    assert len(list(history.glob("intention-*.md"))) == 1
    assert store.get(slug).intention == "Stay in touch twice a year."

    store.set_intention(slug, "   ")
    assert not (store.person_dir(slug) / INTENTION_FILE).exists() and store.get(slug).intention == ""


def test_intention_route(settings):
    store = Store(settings.data_dir)
    slug = store.create("Bảo Châu").slug
    with TestClient(create_app(settings=settings, gemini=None)) as client:
        res = client.put(f"/api/people/{slug}/intention", json={"markdown": INTENTION})
        assert res.status_code == 200, res.text
        assert res.json()["intention"] == INTENTION.strip()
        assert client.get(f"/api/people/{slug}").json()["intention"] == INTENTION.strip()
        assert client.put(f"/api/people/{slug}/intention", json={"markdown": "x" * 20_001}).status_code == 422
        assert client.put("/api/people/nobody/intention", json={"markdown": "x"}).status_code == 404


def test_advisor_sees_the_intention(store):
    slug = store.create("Bảo Châu").slug
    other = store.create("Minh").slug
    store.set_intention(slug, INTENTION)
    advisor = Advisor(store, gem=None, settings=None)

    prompt = advisor.system_prompt([slug])
    assert "[intention: Become close friends]" in prompt  # in the people index
    assert "## My intention" in prompt and "Invite her to the book club's next trip." in prompt
    assert "[intention:" not in next(line for line in prompt.splitlines() if f"(id: {other})" in line)

    tool = advisor.execute_tool("get_person_profile", {"person": slug})
    assert "Invite her to the book club's next trip." in tool["profile"]
