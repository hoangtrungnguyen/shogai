"""Organizations: stored and consumed like people, with their own people, notes and documents."""

import json

import pytest
from fastapi.testclient import TestClient

from shogai import local_llm
from shogai.advisor import Advisor
from shogai.analyzers import AnalysisResult, Item, SubjectContext, render_source_markdown
from shogai.analyzers.text import analyze_text
from shogai.graph import build_graph
from shogai.main import create_app
from shogai.members import new_member, parse_members
from shogai.properties import org_properties_from_links
from shogai.resources import Resources
from shogai.schemas import OrgPersonMention, OrgUpdate, ProfileUpdate, SourceAnalysis, for_org
from shogai.store import InvalidValue, Org
from shogai.synthesis import contact_details, synthesize_profile

from test_api import PNG_1PX, FakeGem, wait_job
from test_local_lookups import plan

# Invented people and organizations only.

OBSERVATION = {"category": "products_services", "statement": "Makes software for harbours.", "evidence": "the note",
               "certainty": "confirmed"}


async def analyze_org(gem, settings, ctx, item, status):
    """What a model could say about a source of Harbor Labs."""
    assert ctx.kind == "org"
    analysis = ctx.schema(SourceAnalysis).model_validate({
        "title": "Harbor Labs", "summary": "What it does.", "about_subject": True, "observations": [OBSERVATION],
        "people": [{"name": "An Phạm", "relation_to_subject": "Designer", "member": True},
                   {"name": "Jonas Weil", "relation_to_subject": "unknown", "member": True},
                   {"name": "Mira Sol", "relation_to_subject": "a customer", "member": False}]})
    return AnalysisResult(item=item, analysis=analysis, model="fake", is_portrait=item.kind == "image",
                          markdown=render_source_markdown(item, analysis, ctx.name) + (item.text or ""))


async def merge_org(gem, settings, org, docs):
    assert isinstance(org, Org)
    return OrgUpdate(summary="Software for harbours.", relationship="a client", aliases=["HL"], tags=["Software"],
                     profile_markdown=f"# {org.name}\n\n- Makes software for harbours [{docs[-1][0].id}]",
                     changes=["Added what it does"], website="https://harborlabs.example", email="made-up@example.org",
                     phone="+84 28 1234 5678")


@pytest.fixture
def client(settings):
    app = create_app(settings=settings, gemini=FakeGem(), analyzers={"text": analyze_org, "image": analyze_org},
                     synthesizer=merge_org)
    with TestClient(app) as c:
        c.post("/api/people", json={"name": "An Phạm", "relationship": "friend"})
        c.post("/api/orgs", json={"name": "Harbor Labs", "relationship": "my employer"})
        yield c


def members(org):
    return [(m["person"], m["name"], m["role"]) for m in org["members"]]


# ------------------------------------------------------------------------------------------------ storage
def test_an_organization_is_kept_beside_the_people(client, settings):
    root = settings.data_dir
    org = client.get("/api/orgs/harbor-labs").json()
    assert org["ref"] == "orgs/harbor-labs" and org["relationship"] == "my employer"
    assert list(org["properties"]) == ["website", "phone", "email", "address", "linkedin", "facebook", "instagram",
                                       "github", "related_webs"]
    assert "priority" not in org["raw"] and "website:\n" in org["raw"] and "about Harbor Labs" in org["body"]
    assert (root / "orgs/harbor-labs/profile.md").is_file()
    assert [p["name"] for p in client.get("/api/people").json()] == ["An Phạm"]
    # The same id in both places is no clash; the same name twice among the organizations is.
    assert client.post("/api/orgs", json={"name": "An Phạm"}).json()["slug"] == "an-pham"
    r = client.post("/api/orgs", json={"name": " harbor  labs"})
    assert r.status_code == 422 and "already" in r.json()["detail"]
    r = client.patch("/api/orgs/harbor-labs/properties", json={"website": "harborlabs.example", "address": " 1 Pier\nRoad "})
    assert r.json()["properties"]["website"] == "https://harborlabs.example"
    assert r.json()["properties"]["address"] == "1 Pier Road"
    assert client.patch("/api/orgs/harbor-labs/properties", json={"priority": 1}).status_code == 422
    assert client.put("/api/orgs/harbor-labs/aliases", json={"aliases": ["HL"]}).json()["aliases"] == ["HL"]
    raw = client.get("/api/orgs/harbor-labs").json()["raw"].replace("# Harbor Labs\n", "# Harbor Labs\n\nBy the river.\n")
    assert "By the river." in client.put("/api/orgs/harbor-labs", json={"markdown": raw}).json()["body"]
    assert client.get("/api/orgs/nowhere").json() == {"detail": "No organization with id 'nowhere'"}
    assert client.delete("/api/orgs/harbor-labs").json()["deleted"] == "harbor-labs"
    assert [o["slug"] for o in client.get("/api/orgs").json()] == ["an-pham"]
    assert [d.name.startswith("harbor-labs-") for d in (root / ".trash/orgs").iterdir()] == [True]


# ------------------------------------------------------------------------------------------------ its people
def test_its_people(client, settings):
    path = settings.data_dir / "orgs/harbor-labs/members.md"
    url = "/api/orgs/harbor-labs/members"
    r = client.post(url, json={"person": "an-pham", "role": "Designer"})
    assert r.status_code == 201 and members(r.json()) == [("an-pham", "An Phạm", "Designer")]
    client.post(url, json={"name": "Jonas Weil — [[x]]", "role": " recruiter\n"})
    assert path.read_text(encoding="utf-8") == ("# People at Harbor Labs\n\n"
                                                "- [[people/an-pham|An Phạm]] — Designer\n- Jonas Weil — recruiter\n")
    assert members(client.get("/api/orgs").json()[0]) == [("an-pham", "An Phạm", "Designer"), (None, "Jonas Weil", "recruiter")]
    for body, why in (({"person": "an-pham"}, "already on the list"), ({"name": "an pham"}, "already on the list"),
                      ({"name": "JONAS WEIL"}, "already on the list"), ({"name": " "}, "Who is it?"),
                      ({"name": "x" * 200}, "120 characters"), ({"name": "Bo", "role": "x" * 300}, "200 characters")):
        r = client.post(url, json=body)
        assert r.status_code == 422 and why in r.json()["detail"], body
    assert client.post(url, json={"person": "nobody"}).status_code == 404
    # Change what someone does, say who a name is, and take someone off the list.
    an, jonas = client.get("/api/orgs/harbor-labs").json()["members"]
    r = client.put(f"{url}/{an['id']}", json={"person": "an-pham", "role": "Head of design"})
    assert members(r.json())[0] == ("an-pham", "An Phạm", "Head of design") and r.json()["members"][0]["id"] == an["id"]
    client.post("/api/people", json={"name": "Jonas K. Weil"})
    r = client.put(f"{url}/{jonas['id']}", json={"person": "jonas-k-weil", "role": "recruiter"})
    assert members(r.json())[1] == ("jonas-k-weil", "Jonas K. Weil", "recruiter")
    assert client.put(f"{url}/{jonas['id']}", json={"name": "X"}).status_code == 404  # that line is gone
    assert members(client.delete(f"{url}/{an['id']}").json()) == [("jonas-k-weil", "Jonas K. Weil", "recruiter")]
    # Without their profile, they stay on the list as a name.
    client.delete("/api/people/jonas-k-weil")
    assert members(client.get("/api/orgs/harbor-labs").json()) == [(None, "Jonas K. Weil", "recruiter")]
    assert list((settings.data_dir / "orgs/harbor-labs/history").glob("members-*.md"))


def test_a_list_written_by_hand_is_kept(client, settings):
    path = settings.data_dir / "orgs/harbor-labs/members.md"
    by_hand = ("---\ntype: list\n---\nWho is who.\n\n* [[An Phạm]]: Designer\n    - sits on floor 2\n\n## Left\n\n"
               "- [[people/an-pham|An]] - on Fridays\n- Bo: finance\n- **Mira Sol**\n\nAsk Bo about the rest.\n")
    path.write_text(by_hand, encoding="utf-8")
    org = client.get("/api/orgs/harbor-labs").json()
    assert members(org) == [("an-pham", "An Phạm", "Designer"), ("an-pham", "An Phạm", "on Fridays"),
                            (None, "Bo", "finance"), (None, "Mira Sol", "")]
    client.put(f"/api/orgs/harbor-labs/members/{org['members'][2]['id']}", json={"name": "Bo", "role": "CFO"})
    client.post("/api/orgs/harbor-labs/members", json={"name": "Lan"})
    assert path.read_text(encoding="utf-8") == by_hand.replace("- Bo: finance", "- Bo — CFO").replace(
        "- **Mira Sol**\n", "- **Mira Sol**\n- Lan\n")


def test_member_lines():
    text = "- An - Bui\n- Jean-Luc\n- [[resources/x]] — y\n- \n1. No\n"
    assert [(m.name, m.person, m.role) for m in parse_members(text)] == [
        ("An", None, "Bui"), ("Jean-Luc", None, ""), ("x", "x", "y")]
    assert new_member("  Jean-Luc  ", role="a [[b]]").line == "- Jean-Luc — a [[b]]"
    assert new_member("An", "an-pham").id == new_member("An P.", "an-pham", "x").id != new_member("An").id


def test_who_else_may_be_part_of_it(client, settings):
    for name in ("Linh Tran", "Bao Vo", "Chi Le", "Dung Ho"):
        client.post("/api/people", json={"name": name})
    write = lambda ref, text: client.put(f"/api/{ref}", json={  # noqa: E731
        "markdown": client.get(f"/api/{ref}").json()["raw"].replace("## Source Log", f"{text}\n\n## Source Log")})
    write("people/linh-tran", "Works at Harbor Labs since 2020.")
    write("people/bao-vo", "Met at [[orgs/harbor-labs|the lab]].")
    write("people/chi-le", "Knows a harbor.")
    write("orgs/harbor-labs", "Dung Ho built the first version.")
    job = client.post("/api/ingest", data={"person": "orgs/harbor-labs", "thoughts": "An designs."}).json()
    assert wait_job(client, job["id"])["status"] == "done"
    client.post("/api/orgs/harbor-labs/members", json={"person": "bao-vo"})
    found = client.get("/api/orgs/harbor-labs").json()["suggestions"]
    assert found == [
        {"person": "an-pham", "name": "An Phạm", "role": "Designer", "why": "Named in s1"},
        {"person": None, "name": "Jonas Weil", "role": "", "why": "Named in s1"},  # not Mira: she is a customer
        {"person": "linh-tran", "name": "Linh Tran", "role": "", "why": "Their profile names it"}]


# ------------------------------------------------------------------------------------------------ consume
def test_consume(client, settings):
    client.post("/api/orgs/harbor-labs/members", json={"name": "Bo"})
    client.post("/api/resources", json={"name": "Pilot plan"})
    r = client.post("/api/ingest", data={
        "person": "orgs/harbor-labs", "thoughts": "They make software, see [[Pilot plan]] and [[An Phạm]].\n028 1234-5678",
        "links": json.dumps([{"url": "https://www.linkedin.com/company/harbor-labs/about"}, "https://harborlabs.example"]),
    }, files=[("files", ("logo.png", PNG_1PX, "image/png"))])
    assert r.status_code == 202 and r.json()["person"] == "orgs/harbor-labs"
    done = wait_job(client, r.json()["id"])
    result = done["result"]
    assert result["person"] == "orgs/harbor-labs" and [s["id"] for s in result["sources"]] == ["s1", "s2", "s3"]
    assert [f["id"] for f in result["failed"]] == ["i4"]  # the website: this app has no analyzer for papers
    org = client.get("/api/orgs/harbor-labs").json()
    assert org["summary"] == "Software for harbours." and org["relationship"] == "my employer"  # yours stays
    assert org["aliases"] == ["HL"] and org["tags"] == ["software"]
    assert org["avatar"].startswith("media/") and client.get(f"/api/orgs/harbor-labs/{org['avatar']}").status_code == 200
    assert org["properties"]["linkedin"] == "https://www.linkedin.com/company/harbor-labs"
    assert org["properties"]["website"] == "https://harborlabs.example"
    assert org["properties"]["phone"] is None and org["properties"]["email"] is None  # not as a source has them
    assert org["body"].endswith("## References\n\n- [[Pilot plan]]\n- [[An Phạm]]")
    note = client.get("/api/orgs/harbor-labs/sources/s1").json()
    assert "- **Products & services** · confirmed — Makes software for harbours." in note["markdown"]
    assert "## People in it\n\n- **An Phạm** — Designer\n" in note["markdown"]
    assert "## Other people\n\n- **Mira Sol** — a customer\n" in note["markdown"]
    assert "org: harbor-labs" in note["markdown"] and "person:" not in note["markdown"]
    assert len(client.get("/api/orgs/harbor-labs/media").json()) == 2
    # Nothing went to a person.
    assert client.get("/api/people/an-pham").json()["source_count"] == 0

    job = client.post("/api/orgs/harbor-labs/rebuild").json()
    assert job["person"] == "orgs/harbor-labs" and wait_job(client, job["id"])["status"] == "done"
    r = client.delete(f"/api/orgs/harbor-labs/{org['avatar']}").json()
    assert r["avatar_cleared"] and r["sources"] == ["s2"]
    assert (settings.data_dir / ".trash/orgs/harbor-labs-media").is_dir()
    assert client.post("/api/ingest", data={"person": "orgs/nowhere", "thoughts": "x"}).status_code == 404
    job = client.post("/api/orgs", json={"name": "Empty"}) and client.post("/api/orgs/empty/rebuild").json()
    assert "This organization has no sources yet." in wait_job(client, job["id"])["error"]


def test_observations_and_undo(client):
    job = client.post("/api/ingest", data={"person": "orgs/harbor-labs", "thoughts": "x"}).json()
    wait_job(client, job["id"])
    url = "/api/orgs/harbor-labs/sources/s1/observations"
    seen = client.get(url).json()["observations"]
    assert seen[0]["category"] == "products_services"
    r = client.put(url, json={"observations": [{**seen[0], "statement": "Makes software for ferries."}]}).json()
    assert "ferries" in client.get("/api/orgs/harbor-labs/sources/s1").json()["markdown"]
    assert client.post(f"/api/corrections/{r['change']['id']}/undo").json()["undone"]
    assert client.get(url).json()["observations"] == seen
    assert client.post("/api/corrections/nope/undo").status_code == 404


async def test_what_the_models_are_asked(settings, store):
    asked = []

    class Gem:
        configured = True

        async def delete_file(self, uploaded):
            assert uploaded is None

        async def generate_structured(self, *, schema, system, contents, **_):
            asked.append((schema, system, contents))
            if issubclass(schema, ProfileUpdate):
                return schema(summary="", profile_markdown="# x"), None
            return schema.model_validate({"title": "t", "summary": "s", "about_subject": True, "observations": [
                OBSERVATION if schema is not SourceAnalysis else {**OBSERVATION, "category": "other"}]}), None

    async def status(_):
        pass

    org = store.orgs.create("Harbor Labs", "my employer")
    store.orgs.set_member("harbor-labs", new_member("Bo", role="CFO"))
    record = store.orgs.add_source("harbor-labs", kind="text", title="t", summary="", markdown="Text")
    await synthesize_profile(Gem(), settings, store.orgs.get("harbor-labs"), [(record, "Text")])
    schema, system, contents = asked.pop()
    assert schema is OrgUpdate and "profile of an organization, Harbor Labs" in system
    assert "- its people (listed by the user): Bo (CFO)\n" in contents
    await synthesize_profile(Gem(), settings, store.create("An Phạm"), [(record, "Text")])
    schema, system, contents = asked.pop()
    assert schema is ProfileUpdate and "organization, " not in system and "its people" not in contents

    for ctx in (SubjectContext("harbor-labs", org.name, org.relationship, [], "", kind="org"),
                SubjectContext("an-pham", "An Phạm", "friend", [], "")):
        await analyze_text(Gem(), settings, ctx, Item(id="i1", kind="text", label="n", text="They sell software."), status)
        schema, system, _ = asked.pop()
        assert (schema is for_org(SourceAnalysis)) == ("subject" in system and "organization (the \"subject\"" in system)
        assert schema is (for_org(SourceAnalysis) if ctx.kind == "org" else SourceAnalysis)
    assert for_org(SourceAnalysis).model_fields["people"].annotation == list[OrgPersonMention]


def test_contact_details_must_be_in_a_source():
    docs = [(None, "Reach us: Hello@HarborLabs.example or (028) 1234 5678, www.harborlabs.example\n1 Pier Road,\n  Đà Nẵng.")]
    update = OrgUpdate(summary="", profile_markdown="", website="https://harborlabs.example/", phone="028 1234-5678",
                       email="hello@harborlabs.example", address="1 Pier Road, Đà Nẵng")
    assert contact_details(update, docs) == {
        "website": "https://harborlabs.example/", "phone": "028 1234-5678", "email": "hello@harborlabs.example",
        "address": "1 Pier Road, Đà Nẵng"}
    invented = OrgUpdate(summary="", profile_markdown="", website="https://other.example", phone="+84 28 1234 5678",
                         email="info@harborlabs.example", address="2 Pier Road")
    assert contact_details(invented, docs) == {}
    assert contact_details(ProfileUpdate(summary="", profile_markdown=""), docs) == {}


def test_properties_from_links():
    assert org_properties_from_links([
        "https://vn.linkedin.com/school/harbor-academy/posts/?x=1", "https://www.facebook.com/harborlabs",
        "https://harborlabs.example/", "https://other.example", "https://github.com/harborlabs", None]) == {
        "linkedin": "https://www.linkedin.com/school/harbor-academy", "facebook": "https://www.facebook.com/harborlabs",
        "github": "https://github.com/harborlabs", "website": "https://harborlabs.example/"}
    assert org_properties_from_links(["https://harborlabs.example/blog/1", "https://www.linkedin.com/in/an"]) == {
        "linkedin": "https://www.linkedin.com/in/an"}


# ------------------------------------------------------------------------------------------------ notes and documents
def test_its_notes_and_documents(client, settings):
    r = client.post("/api/resources", json={"name": "Handbook", "markdown": "How they work.", "org": "harbor-labs"})
    assert r.status_code == 201 and r.json()["org"] == "harbor-labs"
    client.put("/api/resources/handbook/file", files={"file": ("rules.md", b"# Rules\n\nBe kind.", "text/markdown")})
    client.post("/api/resources", json={"name": "Ports", "markdown": "[[harbor labs]] is in it."})
    org = client.get("/api/orgs/harbor-labs").json()
    assert [(d["slug"], d["file"]["kind"]) for d in org["resources"]] == [("handbook", "md")]
    assert org["backlinks"] == [{"kind": "resource", "slug": "ports", "name": "Ports"}]
    assert (settings.data_dir / "resources/handbook.md").read_text(encoding="utf-8").count("org: harbor-labs") == 1
    # Saving without saying keeps it; "" takes it out.
    assert client.put("/api/resources/handbook", json={"name": "Handbook"}).json()["org"] == "harbor-labs"
    assert client.put("/api/resources/handbook", json={"name": "Handbook", "org": ""}).json()["org"] is None
    r = client.put("/api/resources/handbook", json={"name": "Handbook", "org": "nowhere"})
    assert r.status_code == 422 and "isn't here any more" in r.json()["detail"]
    # Without the organization, its documents are still there.
    client.put("/api/resources/handbook", json={"name": "Handbook", "org": "harbor-labs"})
    client.delete("/api/orgs/harbor-labs")
    assert client.get("/api/resources/handbook").status_code == 200


def test_links(client, store, settings):
    client.post("/api/orgs", json={"name": "Deep Work"})
    client.put("/api/orgs/harbor-labs/aliases", json={"aliases": ["HL", "An"]})
    client.post("/api/resources", json={"name": "Deep Work"})
    client.post("/api/resources", json={"name": "Notes", "markdown":
        "[[Harbor Labs]] [[HL|x]] [[orgs/harbor-labs]] [[orgs/gone]] [[Deep Work]] [[resources/deep-work]] [[harbor-labs]]"})
    leads = {x["target"]: x["to"] and f"{x['to']['kind']}/{x['to']['slug']}"
             for x in client.get("/api/resources/notes").json()["links"]}
    assert leads == {"Harbor Labs": "org/harbor-labs", "HL": "org/harbor-labs", "orgs/harbor-labs": "org/harbor-labs",
                     "orgs/gone": None, "Deep Work": "org/deep-work", "resources/deep-work": "resource/deep-work",
                     "harbor-labs": "org/harbor-labs"}
    # In a person's profile: a link to its page, and nobody missing from the circle.
    raw = client.get("/api/people/an-pham").json()["raw"]
    client.put("/api/people/an-pham", json={"markdown": raw.replace(
        "## Source Log", "## References\n\n- [[Harbor Labs]]\n- [[orgs/harbor-labs|HL]]\n- [[Nobody]]\n\n## Source Log")})
    assert [x["to"] and x["to"]["kind"] for x in client.get("/api/people/an-pham").json()["links"]] == ["org", "org", None]
    graph = client.get("/api/graph").json()
    assert "Nobody" in str(graph) and "Harbor Labs" not in str(graph)
    assert build_graph(store, ["Harbor Labs"])["edges"] == []
    # A renamed resource is renamed in what is written about organizations too.
    raw = client.get("/api/orgs/harbor-labs").json()["raw"]
    client.put("/api/orgs/harbor-labs", json={"markdown": raw.replace("## Source Log", "See [[Notes]].\n\n## Source Log")})
    client.put("/api/resources/notes", json={"name": "Field notes"})
    assert "See [[Field notes]]." in client.get("/api/orgs/harbor-labs").json()["body"]


# ------------------------------------------------------------------------------------------------ search and advisor
@pytest.fixture
def known(store):
    """Harbor Labs, with An and Bo in it, a source and a handbook."""
    store.create("An Phạm", "friend")
    store.create("Linh Tran")
    store.orgs.create("Harbor Labs", "my employer", ["HBL"])
    store.orgs.save_profile("harbor-labs", body="# Harbor Labs\n\n- Makes [[Slow Reading]] software for ports [s1]\n",
                            meta_updates={"summary": "Software for ports."})
    store.orgs.add_source("harbor-labs", kind="text", title="Lunch", summary="", markdown="They pay for lunch on Fridays.")
    store.orgs.set_member("harbor-labs", new_member("An Phạm", "an-pham", "Designer"))
    store.orgs.set_member("harbor-labs", new_member("Bo"))
    found = Resources(store)
    found.create("Slow Reading", markdown="Recommended by [[HBL]].")
    found.create("Handbook", markdown="Rules of the house.", org="harbor-labs")
    return store


def test_search(known):
    assert [(h["person"], h["name"], h["source_id"]) for h in known.search_notes("lunch")] == [
        ("orgs/harbor-labs", "Harbor Labs", "s1")]
    assert known.search("fridays")[0]["person"] == "orgs/harbor-labs"
    assert known.orgs.search_notes("lunch") == known.search_notes("lunch")


def test_the_advisor_reads_them(settings, known):
    adv = Advisor(known, None, settings)
    prompt = adv.system_prompt([])
    assert "THE USER'S ORGANIZATIONS (1)" in prompt
    assert ("- [Harbor Labs](/orgs/harbor-labs) — my employer — Software for ports. (aka HBL) "
            "[people: An Phạm (Designer); Bo]\n") in prompt
    assert "PEOPLE IN THE KNOWLEDGE BASE (2)" in prompt
    names = [d.name for d in adv.declarations()]
    assert names[-2:] == ["get_organization", "get_resource"]
    for ref in ("orgs/harbor-labs", "/orgs/harbor-labs", "Harbor Labs", "hbl"):
        read = adv.execute_tool("get_organization", {"organization": ref})
        assert read["id"] == "orgs/harbor-labs", ref
    text = read["profile"]
    assert "Makes [Slow Reading](/resources/slow-reading) software for ports [s1]" in text
    assert "- An Phạm (id: an-pham) — Designer (to the user: friend)\n- Bo\n" in text
    assert "- [Handbook](/resources/handbook): Rules of the house." in text
    assert "- [Slow Reading](/resources/slow-reading): Recommended by HBL." in text
    assert "The user's organizations: Harbor Labs." in adv.execute_tool("get_organization", {"organization": "?"})["error"]
    assert adv.tool_label("get_organization", {"organization": "orgs/harbor-labs"}) == "Reading Harbor Labs's profile"
    source = adv.execute_tool("get_source", {"person": "orgs/harbor-labs", "source_id": "s1"})
    assert source["person"] == "orgs/harbor-labs" and "about this organization" in source["which"]
    assert adv.tool_label("get_source", {"person": "orgs/harbor-labs", "source_id": "s1"}) == "Opening source s1 of Harbor Labs"
    # A person's profile says where they are.
    person = adv.execute_tool("get_person_profile", {"person": "an-pham"})["profile"]
    assert "## Organizations they are part of" in person
    assert "- [Harbor Labs](/orgs/harbor-labs) — Designer (to the user: my employer)" in person
    assert "Organizations" not in adv.execute_tool("get_person_profile", {"person": "linh-tran"})["profile"]
    prompt = adv.system_prompt(["orgs/harbor-labs", "an-pham", "orgs/harbor-labs", "orgs/gone"])
    assert prompt.count("=== PROFILE: Harbor Labs (id: orgs/harbor-labs) ===") == 1
    assert "focused on the following people and organizations" in prompt
    hits = adv.execute_tool("search_notes", {"query": "fridays", "people": ["orgs/harbor-labs"]})["results"]
    assert [h["person"] for h in hits] == ["orgs/harbor-labs"]


def test_without_organizations_nothing_changes_for_the_advisor(settings, store):
    store.create("An Phạm")
    adv = Advisor(store, None, settings)
    assert "ORGANIZATIONS" not in adv.system_prompt(["an-pham"])
    assert "get_organization" not in [d.name for d in adv.declarations()]


async def test_the_local_model_gets_the_organization_a_question_names(settings, known, monkeypatch):
    adv = Advisor(known, None, settings)
    monkeypatch.setattr(local_llm, "structured", plan())

    async def looked_up(text, focus=()):
        return await adv.local_lookups([{"role": "user", "content": text}], list(focus))
    assert await looked_up("Who works at Harbor Labs?") == (["orgs/harbor-labs"], ["Harbor Labs"], [], [])
    assert await looked_up("who is at HBL?") == (["orgs/harbor-labs"], ["Harbor Labs"], [], [])
    assert (await looked_up("Who works there, at harbor labs?", ["orgs/harbor-labs"]))[0] == []
    people, _, sources, _ = await looked_up("Quote my latest note about Harbor Labs")
    assert (people, sources) == ([], [("orgs/harbor-labs", "s1")])
    assert adv.mentioned_orgs("the harbor, labs and hbl") == []
    prompt = adv.system_prompt([], local=True)
    assert "- [Harbor Labs](/orgs/harbor-labs) — my employer\n" in prompt and "Software for ports" not in prompt


def test_errors_name_the_kind(store):
    with pytest.raises(InvalidValue, match="organization"):
        store.orgs.create("Harbor Labs") and store.orgs.create("HARBOR LABS")
