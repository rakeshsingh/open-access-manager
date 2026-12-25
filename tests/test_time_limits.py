"""Time-limited membership: adding, changing and showing end dates."""

from datetime import timedelta

from conftest import SECRET
from oam import auth
from test_membership import dept, later


def add(world, role, *ids, who="boss", expect=None, **extra):
    holders = [{"kind": "identity", "id": i} for i in ids]
    return world.call(
        who, "POST", f"/roles/{role}/members", {"holders": holders} | extra, expect=expect
    )


def change(world, key, until, who="boss", expect=None):
    world.call(who, "PUT", f"/assignments/{key}/end-date", {"valid_until": until}, expect)


def until(world, key):
    return world.sql(
        "SELECT nullif(valid_until, 'infinity') AS t FROM role_assignment WHERE id::text = %s",
        (key,),
    )[0]["t"]


def test_several_members_are_added_with_one_end_date(world):
    world.role("ops")
    assert add(world, "ops", "dev", "bot", "etl", "dev", valid_until=later()) == {"added": 3}
    world.work()
    assert world.members("ops") == {"dev", "bot", "etl"}
    world.sql("UPDATE effective_member SET valid_until = now() WHERE role_id = 'ops'")
    assert world.members("ops") == set()


def test_adding_several_is_all_or_nothing_and_names_the_problem(world):
    world.role("ops")
    world.assign("ops", identity_id="dev")
    error = add(world, "ops", "ana", "dev", expect=409)["error"]
    assert error.startswith("Dev: ")
    world.work()
    assert world.members("ops") == {"dev"}


def test_high_risk_roles_need_an_end_date_when_adding_and_changing(world):
    world.role("prod", risk="high")
    add(world, "prod", "dev", expect=422)
    key = world.assign("prod", identity_id="dev", valid_until=later())
    change(world, key, None, expect=422)
    change(world, key, later(90))


def test_end_date_can_be_extended_shortened_and_removed(world):
    world.role("ops")
    key = world.assign("ops", identity_id="dev", valid_until=later(1))
    world.work()
    first = until(world, key)
    change(world, key, later(30))
    assert until(world, key) > first + timedelta(days=28)
    world.work()
    # The old end date passing must not remove anyone.
    world.sql("UPDATE recompute_job SET run_after = now() WHERE role_id = 'ops'")
    world.work()
    assert world.members("ops") == {"dev"}
    change(world, key, None)
    assert until(world, key) is None
    world.work()
    rows = world.sql("SELECT valid_until = 'infinity' AS forever FROM effective_member")
    assert all(r["forever"] for r in rows)
    actions = [r["action"] for r in world.sql("SELECT action FROM audit_event ORDER BY id")]
    assert actions.count("member.end_changed") == 2


def test_downstream_systems_hear_about_a_new_end_date(world):
    world.role("ops")
    key = world.assign("ops", identity_id="dev", valid_until=later(1))
    world.work()
    cursor = world.call("service", "GET", "/changes")["cursor"]
    change(world, key, later(30))
    world.work()
    events = world.call("service", "GET", f"/changes?after={cursor}")["events"]
    assert [e["data"]["end_changed"] for e in events] == [["dev"]]


def test_a_shorter_end_date_applies_while_a_large_removal_is_held(world):
    world.role("ops")
    world.rule("ops", {"any": [dept("Eng"), dept("Finance")]})
    key = world.assign("ops", identity_id="bot", valid_until=later(60))
    world.work()
    world.rule("ops", dept("Nowhere"))
    world.work()
    assert world.state("ops") == "held"
    change(world, key, later(1))
    world.work()
    row = world.sql(
        "SELECT valid_until < now() + interval '2 days' AS soon FROM current_member "
        "WHERE role_id = 'ops' AND identity_id = 'bot'"
    )
    assert row == [{"soon": True}]


def test_who_may_change_an_end_date(world):
    world.role("ops")
    world.role("team")
    world.assign("ops", "maintainer", identity_id="lead")
    person = world.assign("ops", identity_id="dev", valid_until=later())
    nested = world.assign("ops", role_id="team", valid_until=later())
    change(world, person, later(60), who="ana", expect=403)
    change(world, person, later(60), who="lead")
    change(world, nested, later(60), who="lead", expect=403)
    change(world, nested, later(60))


def test_end_date_must_be_in_the_future_and_the_membership_current(world):
    world.role("ops")
    key = world.assign("ops", identity_id="dev", valid_until=later())
    change(world, key, later(-1), expect=422)
    owner = world.assign("ops", "owner", identity_id="ana")
    change(world, owner, later(), expect=404)
    world.end(key)
    change(world, key, later(), expect=404)


def test_filters_and_ending_soon(world):
    world.role("ops")
    world.role("other", owner="raj")
    world.rule("ops", dept("Finance"))
    world.assign("ops", identity_id="dev", valid_until=later(3))
    world.assign("ops", identity_id="bot", valid_until=later(60))
    world.assign("other", identity_id="etl", valid_until=later(3), who="raj")
    world.work()

    def page(path, who):
        world.client.cookies.clear()
        world.client.cookies.set(auth.COOKIE, auth.make_session(SECRET, who))
        return world.client.get(path).text

    limited = page("/roles/ops?show=limited", "boss")
    assert "/identities/dev" in limited and "/identities/bot" in limited
    assert 'href="/identities/raj"' not in limited
    home = page("/", "boss")
    assert "/identities/dev" in home
    assert "/identities/bot" not in home  # not soon
    assert "/identities/etl" not in home  # someone else's role
    assert "/identities/etl" in page("/", "admin")


def test_role_search_offers_only_roles_you_can_change(world):
    world.role("ops")
    world.role("ops-two", owner="raj")
    find = "/search?q=ops&grantable=true"
    assert [r["id"] for r in world.call("boss", "GET", find)] == ["ops"]
    assert len(world.call("admin", "GET", find)) == 2
    assert world.call("dev", "GET", find) == []


def test_attribute_suggestions(world):
    assert world.call("dev", "GET", "/attributes/department/values") == ["Eng", "Finance", "IT"]
    world.call("dev", "GET", "/attributes/email/values", expect=404)
