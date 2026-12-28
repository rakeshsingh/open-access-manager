"""The page that lists every group someone manages or created."""

from conftest import SECRET
from oam import auth, queries


def yours(world, who):
    with world.pool.connection() as conn:
        found = queries.your_groups(conn, who)
    return {
        r["id"]: {k for k in ("owner", "maintainer", "creator") if r[k]}
        for r in found
        if r["id"] != "oam-admins"
    }


def test_groups_you_own_maintain_or_created(world):
    world.group("owned")
    world.group("kept", owner="raj")
    world.group("other", owner="raj")
    world.assign("kept", "maintainer", who="raj", identity_id="boss")
    assert yours(world, "boss") == {"owned": {"owner"}, "kept": {"maintainer"}}
    assert yours(world, "admin") == {k: {"creator"} for k in ("owned", "kept", "other")}
    assert yours(world, "dev") == {}


def test_managing_through_another_group_counts(world):
    world.group("team")
    world.group("ops")
    world.assign("team", identity_id="dev")
    world.assign("ops", "owner", group_id="team")
    world.work()
    assert yours(world, "dev") == {"ops": {"owner"}}


def test_creating_a_group_gives_no_rights_over_it(world):
    world.group("ops")
    world.sql("UPDATE access_group SET created_by = 'dev' WHERE id = 'ops'")
    assert yours(world, "dev") == {"ops": {"creator"}}
    world.assign("ops", who="dev", identity_id="bot", expect=403)
    assert world.call("dev", "GET", "/search?q=ops&grantable=true") == []


def test_archived_groups_are_left_out(world):
    world.group("ops")
    world.call("boss", "POST", "/groups/ops/archive")
    assert yours(world, "boss") == {}


def test_history_from_when_groups_were_called_roles_still_reads_well(world):
    world.group("ops")
    world.sql(
        "INSERT INTO audit_event (actor, action, group_id, detail) "
        "VALUES ('boss', 'role.archived', 'ops', '{}')"
    )
    world.client.cookies.clear()
    world.client.cookies.set(auth.COOKIE, auth.make_session(SECRET, "boss"))
    page = world.client.get("/groups/ops?tab=history").text
    assert "Archived this group" in page and "role." not in page
