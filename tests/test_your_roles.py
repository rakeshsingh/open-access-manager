"""The page that lists every role someone manages or created."""

from oam import queries


def yours(world, who):
    with world.pool.connection() as conn:
        found = queries.your_roles(conn, who)
    return {
        r["id"]: {k for k in ("owner", "maintainer", "creator") if r[k]}
        for r in found
        if r["id"] != "oam-admins"
    }


def test_roles_you_own_maintain_or_created(world):
    world.role("owned")
    world.role("kept", owner="raj")
    world.role("other", owner="raj")
    world.assign("kept", "maintainer", who="raj", identity_id="boss")
    assert yours(world, "boss") == {"owned": {"owner"}, "kept": {"maintainer"}}
    assert yours(world, "admin") == {k: {"creator"} for k in ("owned", "kept", "other")}
    assert yours(world, "dev") == {}


def test_managing_through_another_role_counts(world):
    world.role("team")
    world.role("ops")
    world.assign("team", identity_id="dev")
    world.assign("ops", "owner", role_id="team")
    world.work()
    assert yours(world, "dev") == {"ops": {"owner"}}


def test_creating_a_role_gives_no_rights_over_it(world):
    world.role("ops")
    world.sql("UPDATE role SET created_by = 'dev' WHERE id = 'ops'")
    assert yours(world, "dev") == {"ops": {"creator"}}
    world.assign("ops", who="dev", identity_id="bot", expect=403)
    assert world.call("dev", "GET", "/search?q=ops&grantable=true") == []


def test_archived_roles_are_left_out(world):
    world.role("ops")
    world.call("boss", "POST", "/roles/ops/archive")
    assert yours(world, "boss") == {}
