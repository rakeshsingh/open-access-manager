"""Recording when a group's members were last reviewed."""

from test_membership import dept


def review(world, group, who="boss", expect=None, seen=None):
    seen = seen or world.call("dev", "GET", f"/groups/{group}")["members_hash"]
    world.call(who, "POST", f"/groups/{group}/review", {"members_hash": seen}, expect)


def last(world, group):
    found = world.call("dev", "GET", f"/groups/{group}")
    return found["reviewed_at"], found["reviewed_by"]


def test_an_owner_records_a_review(world):
    world.group("ops")
    world.assign("ops", identity_id="dev")
    world.work()
    assert last(world, "ops") == (None, None)
    review(world, "ops")
    when, who = last(world, "ops")
    assert when and who == "Boss"
    rows = world.sql("SELECT actor, detail FROM audit_event WHERE action = 'members.reviewed'")
    assert rows == [{"actor": "boss", "detail": {"members": 1}}]


def test_only_owners_and_admins_review(world):
    world.group("ops")
    world.assign("ops", "maintainer", identity_id="lead")
    world.work()
    review(world, "ops", who="lead", expect=403)
    review(world, "ops", who="dev", expect=403)
    review(world, "ops", who="admin")


def test_a_review_covers_only_the_members_that_were_shown(world):
    world.group("ops")
    key = world.assign("ops", identity_id="dev")
    world.work()
    seen = world.call("boss", "GET", "/groups/ops")["members_hash"]
    world.end(key)
    world.assign("ops", identity_id="bot")
    review(world, "ops", expect=409, seen=seen)  # still updating
    world.work()
    review(world, "ops", expect=409, seen=seen)  # same number of members, other people
    assert last(world, "ops") == (None, None)
    review(world, "ops")


def test_no_review_while_a_large_removal_is_held(world):
    world.group("ops")
    world.rule("ops", {"any": [dept("Eng"), dept("Finance")]})
    world.work()
    world.rule("ops", dept("Nowhere"))
    world.work()
    assert world.state("ops") == "held"
    review(world, "ops", expect=409)
