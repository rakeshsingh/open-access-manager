import pytest

from conftest import SECRET, STAFF, person
from oam import auth
from oam.app import create_app
from oam.config import Settings
from test_membership import dept, later


def test_sign_in_is_required_and_cannot_be_forged(world):
    world.call(None, "GET", "/groups", expect=401)
    for cookie in (auth.make_session("x" * 40, "admin"), "junk", auth.make_session(SECRET, "bot")):
        world.client.cookies.clear()
        world.client.cookies.set(auth.COOKIE, cookie)
        assert world.client.get("/api/v1/groups").status_code == 401


def test_cross_site_requests_are_refused(world):
    world.client.cookies.set(auth.COOKIE, auth.make_session(SECRET, "admin"))
    url = "/api/v1/groups/oam-admins/archive"
    assert world.client.post(url, headers={"Origin": "https://evil.example"}).status_code == 403
    assert world.client.post(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # From this site it gets through to the real answer.
    assert world.client.post(url, headers={"Origin": "http://testserver"}).status_code == 409


def test_works_behind_a_proxy_that_rewrites_the_host(world):
    """Codespaces sends Host: localhost with the public address as Origin."""
    headers = {
        "Host": "localhost:8000",
        "Origin": "https://example-8000.app.github.dev",
        "Sec-Fetch-Site": "same-origin",
    }
    r = world.client.post(
        "/sign-in", data={"identity_id": "boss"}, headers=headers, follow_redirects=False
    )
    assert (r.status_code, r.headers["location"]) == (303, "/")
    for site in ("cross-site", "same-site"):
        r = world.client.post(
            "/sign-in", data={"identity_id": "boss"}, headers=headers | {"Sec-Fetch-Site": site}
        )
        assert r.status_code == 403


def test_service_token_is_separate_from_people(world):
    world.call("admin", "GET", "/changes", expect=401)
    world.call("service", "GET", "/groups", expect=401)


@pytest.mark.parametrize(
    "settings",
    [
        Settings("x"),
        Settings("x", "oidc", SECRET),
        Settings("x", "dev", "short"),
        Settings("x", "dev", SECRET, "short"),
    ],
)
def test_app_refuses_unsafe_settings(settings):
    with pytest.raises(SystemExit):
        create_app(settings)


def test_who_may_do_what(world):
    world.group("r1")
    world.group("other")
    world.assign("r1", "maintainer", identity_id="lead")
    # Maintainers edit named members, and nothing else.
    key = world.assign("r1", who="lead", identity_id="dev")
    world.assign("r1", "maintainer", who="lead", identity_id="dev", expect=403)
    world.assign("r1", who="lead", group_id="other", expect=403)
    world.rule("r1", dept("Eng"), who="lead", expect=403)
    out = world.assign("r1", "excluded", who="lead", identity_id="raj")
    world.end(out, who="lead", expect=403)
    world.end(key, who="lead")
    # Everyone else can only look.
    world.assign("r1", who="dev", identity_id="dev", expect=403)
    world.rule("r1", dept("Eng"), who="dev", expect=403)
    world.call("dev", "POST", "/groups/r1/rule/preview", {"definition": dept("Eng")}, 403)
    world.call("dev", "GET", "/groups/r1")
    new = {"id": "x1", "name": "x", "risk_tier": "low", "owner_id": "dev"}
    world.call("dev", "POST", "/groups", new, 403)
    # Admins can manage any group.
    world.rule("r1", dept("Eng"), who="admin")


def test_a_group_can_own_a_group(world):
    world.group("team")
    world.group("r1")
    world.assign("r1", "owner", group_id="team")
    world.rule("r1", dept("Eng"), who="raj", expect=403)
    world.assign("team", identity_id="raj")
    world.work()
    world.rule("r1", dept("Eng"), who="raj")


def test_last_owner_cannot_be_removed(world):
    world.group("r1")
    key = world.call("boss", "GET", "/groups/r1")["assignments"][0]["id"]
    world.end(key, expect=409)
    world.assign("r1", "owner", identity_id="bot", expect=422)
    world.assign("r1", "owner", identity_id="ana")
    world.end(key)
    world.rule("r1", dept("Eng"), who="boss", expect=403)


def test_high_risk_groups_need_a_second_person_and_end_dates(world):
    world.group("prod", risk="high")
    world.assign("prod", "owner", identity_id="ana")
    assert world.rule("prod", dept("Eng"))["status"] == "draft"
    world.work()
    assert world.members("prod") == set()
    decide, yes = "/groups/prod/rule/1/decision", {"approve": True}
    world.call("boss", "POST", decide, yes, 403)
    world.call("dev", "POST", decide, yes, 403)
    world.call("ana", "POST", decide, yes)
    world.call("ana", "POST", decide, yes, 409)
    world.work()
    assert world.members("prod") == {"boss", "lead", "dev"}
    world.assign("prod", identity_id="raj", expect=422)
    world.assign("prod", identity_id="raj", valid_until=later())


def test_a_newer_draft_replaces_the_old_one(world):
    world.group("prod", risk="high")
    world.assign("prod", "owner", identity_id="ana")
    world.rule("prod", dept("Eng"))
    world.rule("prod", dept("IT"))
    world.call("ana", "POST", "/groups/prod/rule/1/decision", {"approve": True}, 409)
    world.call("ana", "POST", "/groups/prod/rule/2/decision", {"approve": True})


def test_preview_changes_nothing(world):
    world.group("r1")
    world.assign("r1", identity_id="ana")
    world.work()
    url = "/groups/r1/rule/preview"
    p = world.call("boss", "POST", url, {"definition": dept("Eng")})
    assert (p["total"], p["added"], p["removed"]) == (4, 3, 0)
    assert world.members("r1") == {"ana"}
    assert world.call("boss", "GET", "/groups/r1")["rules"] == {}
    world.call("boss", "POST", url, {"definition": {"reports_to": "nobody"}}, 422)


def test_bad_input_is_explained(world):
    world.group("r1")
    world.assign("r1", identity_id="nobody", expect=422)
    world.assign("r1", expect=422)
    world.assign("r1", identity_id="dev", group_id="r1", expect=422)
    world.assign("r1", identity_id="dev", valid_until="2001-01-01T00:00:00Z", expect=422)
    world.assign("r1", identity_id="dev", valid_until="2099-01-01T00:00:00", expect=422)
    world.assign("r1", identity_id="dev")
    world.assign("r1", identity_id="dev", expect=409)
    world.end("not-a-uuid", expect=404)
    world.call("boss", "GET", "/groups/missing", expect=404)


def test_archiving(world):
    world.group("child")
    world.group("parent")
    world.assign("child", identity_id="dev")
    key = world.assign("parent", group_id="child")
    world.work()
    world.call("boss", "POST", "/groups/child/archive", expect=409)
    world.end(key)
    world.call("boss", "POST", "/groups/child/archive")
    assert world.members("child") == set()
    world.assign("child", identity_id="ana", expect=409)


@pytest.mark.parametrize(
    "rows",
    [
        [person("x"), person("x")],
        [person("x", manager_id="nobody")],
        [person("x", manager_id="bot")],
        [person("bot")],
        [{"id": "x", "kind": "agent", "name": "x"}],
        [person("x", surprise=1)],
    ],
)
def test_bad_imports_are_refused(world, rows):
    world.call("service", "POST", "/identities/import", {"identities": rows}, 422)


def test_import_order_does_not_matter(world):
    world.load(person("x", manager_id="y"), person("y"))


def test_a_broken_feed_cannot_deactivate_everyone(world):
    crowd = [person(f"p{n}") for n in range(30)]
    world.load(*crowd)
    gone = [p | {"status": "inactive"} for p in crowd]
    world.call("service", "POST", "/identities/import", {"identities": gone}, 409)
    assert world.load(*gone, allow_mass_deactivation=True)["deactivated"] == 30


def test_change_feed_resumes_without_gaps_or_repeats(world):
    cursor = world.call("service", "GET", "/changes?limit=5000")["cursor"]
    world.group("r1")
    world.assign("r1", identity_id="dev")
    world.work()
    world.load(STAFF[3] | {"status": "inactive"})
    world.work()
    seen, more = [], True
    while more:
        page = world.call("service", "GET", f"/changes?limit=2&after={cursor}")
        seen += page["events"]
        cursor, more = page["cursor"], page["more"]
    assert [(e["type"], e["subject"], e["data"]) for e in seen] == [
        ("group.changed", "r1", {}),
        ("group.members_changed", "r1", {"added": ["dev"], "removed": [], "end_changed": []}),
        ("identity.deactivated", "dev", {}),
        ("group.members_changed", "r1", {"added": [], "removed": ["dev"], "end_changed": []}),
    ]


def test_change_feed_waits_for_slower_transactions(world):
    cursor = world.call("service", "GET", "/changes?limit=5000")["cursor"]
    add = "INSERT INTO outbox (type, subject_id, payload) VALUES (%s, 'x', '{}')"
    with world.pool.connection() as slow:
        slow.execute(add, ("slow",))
        world.sql(add, ("fast",))
        first = world.call("service", "GET", f"/changes?after={cursor}")
        assert first["events"] == []
    second = world.call("service", "GET", f"/changes?after={first['cursor']}")
    assert {e["type"] for e in second["events"]} == {"slow", "fast"}


def test_scim_export(world):
    world.group("r1")
    world.assign("r1", identity_id="bot", valid_until=later())
    world.rule("r1", dept("Eng"))
    world.work()
    users = world.call("service", "GET", "/export/users")["Resources"]
    lead = next(u for u in users if u["id"] == "lead")
    enterprise = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
    assert lead["active"] is True
    assert lead[enterprise] == {"department": "Eng", "manager": {"value": "boss"}}
    workloads = world.call("service", "GET", "/export/workloads")["Resources"]
    assert {w["id"]: w["sponsor"]["value"] for w in workloads} == {"bot": "ana", "etl": "raj"}
    grants, after, more = [], "", True
    while more:
        page = world.call("service", "GET", f"/export/grants?limit=2&after={after}")
        grants += page["Resources"]
        after, more = page["cursor"], page["more"]
    mine = [g for g in grants if g["group"]["value"] == "r1"]
    assert {g["member"]["value"] for g in mine} == {"boss", "lead", "dev", "bot"}
    assert [g["member"]["value"] for g in mine if "validUntil" in g] == ["bot"]


def test_every_page_renders_and_escapes(world):
    evil = "<script>alert(1)</script>"
    world.load(STAFF[4] | {"name": evil})
    world.group("prod", risk="high")
    world.rule("prod", {"any": [{"reports_to": "boss"}, dept(evil)]})
    world.assign("prod", identity_id="bot", valid_until=later(), reason=evil)
    world.work()
    world.load(STAFF[4] | {"name": evil, "status": "inactive"})
    world.client.cookies.clear()
    world.client.cookies.set(auth.COOKIE, auth.make_session(SECRET, "admin"))
    for path in (
        "/", "/groups",
        "/groups?mine=true", "/groups?q=zzz", "/people?kind=agent",
        "/groups/prod?tab=rule", "/groups/prod?tab=owners", "/groups/prod?tab=exclusions",
        "/groups/prod?tab=history", "/groups/prod?tab=settings", "/groups/prod?show=limited",
        "/groups/new", "/groups/prod", "/groups/oam-admins",
        "/groups/prod?q=bot", "/identities/ana", "/identities/bot", "/attention", "/sign-in",
        "/sign-in?q=%3Cscript%3E", "/healthz",
    ):  # fmt: skip
        r = world.client.get(path)
        assert r.status_code == 200, path
        assert evil not in r.text, path
        assert "default-src 'self'" in r.headers["content-security-policy"]
    assert world.client.get("/groups/nope").status_code == 404
    world.client.cookies.clear()
    assert world.client.get("/", follow_redirects=False).headers["location"] == "/sign-in"
