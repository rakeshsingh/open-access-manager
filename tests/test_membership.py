from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from conftest import STAFF, person
from oam import worker


def later(days=1):
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def dept(name):
    return {"attr": "department", "op": "eq", "value": name}


SENIOR_SOFTWARE = {
    "all": [
        {"attr": "job_family", "op": "eq", "value": "software"},
        {"attr": "job_level", "op": "gte", "value": 6},
    ]
}


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ({"reports_to": "boss"}, {"lead", "ana", "raj"}),
        ({"reports_to": "boss", "depth": "all"}, {"lead", "dev", "ana", "raj"}),
        (dept("Eng"), {"boss", "lead", "dev"}),
        ({"attr": "department", "op": "in", "value": ["Finance", "IT"]}, {"admin", "ana", "raj"}),
        (SENIOR_SOFTWARE, {"boss", "lead"}),
        ({"any": [dept("IT"), {"all": [dept("Eng"), {"reports_to": "lead"}]}]}, {"admin", "dev"}),
    ],
)
def test_dynamic_rules(world, rule, expected):
    world.role("r1")
    world.rule("r1", rule)
    assert world.members("r1") == set()  # nothing happens until the worker runs
    assert world.state("r1") == "updating"
    world.work()
    assert world.members("r1") == expected
    assert world.state("r1") == "current"


def test_static_people_systems_and_agents(world):
    world.role("r1")
    for i in ("dev", "bot", "etl"):
        world.assign("r1", identity_id=i)
    world.work()
    assert world.members("r1") == {"dev", "bot", "etl"}


def test_access_ends_on_time_even_if_the_worker_is_late(world):
    world.role("r1")
    key = world.assign("r1", identity_id="dev", valid_until=later())
    world.work()
    assert world.members("r1") == {"dev"}
    world.sql("UPDATE effective_member SET valid_until = now() - interval '1 second'")
    assert world.members("r1") == set()
    world.pass_time("r1", key)
    world.work()
    assert world.sql("SELECT 1 FROM effective_member WHERE role_id = 'r1'") == []


def test_expiry_is_scheduled_and_a_future_start_waits(world):
    world.role("r1")
    key = world.assign("r1", identity_id="dev", valid_from=later(1), valid_until=later(2))
    world.work()
    assert world.members("r1") == set()
    waiting = world.sql("SELECT cause FROM recompute_job WHERE role_id = 'r1' ORDER BY run_after")
    assert [w["cause"] for w in waiting] == ["member_added", "member_expired"]
    assert world.state("r1") == "current"
    world.pass_time("r1", key, started_only=True)
    world.work()
    assert world.members("r1") == {"dev"}


def test_one_reason_ending_keeps_the_other(world):
    world.role("r1")
    world.rule("r1", dept("Eng"))
    key = world.assign("r1", identity_id="dev", reason="on call")
    world.work()
    rows = world.call("boss", "GET", "/roles/r1/members?q=dev")
    assert [x["type"] for x in rows[0]["reasons"]] == ["rule", "static"]
    world.end(key)
    world.work()
    assert "dev" in world.members("r1")


def test_nested_roles_follow_changes_and_take_the_earlier_end(world):
    for r in ("child", "parent", "top"):
        world.role(r)
    world.assign("parent", role_id="child")
    world.assign("top", role_id="parent", valid_until=later(1))
    key = world.assign("child", identity_id="dev", valid_until=later(5))
    world.work()
    assert world.members("top") == {"dev"}
    rows = world.sql("SELECT * FROM current_member WHERE identity_id = 'dev'")
    ends = {r["role_id"]: r["valid_until"] for r in rows}
    assert ends["top"] < ends["parent"] == ends["child"]
    world.end(key)
    world.work()
    assert world.members("top") == set()


def test_loops_are_refused(world):
    for r in ("a1", "b1", "c1"):
        world.role(r)
    world.assign("a1", role_id="b1")
    world.assign("b1", role_id="c1")
    world.assign("c1", role_id="a1", expect=409)
    world.assign("c1", "excluded", role_id="a1", expect=409)
    world.assign("a1", role_id="a1", expect=409)


def test_exclusions_win_and_do_not_leak_to_parents(world):
    for r in ("child", "parent", "blocked"):
        world.role(r)
    world.rule("child", dept("Eng"))
    world.assign("parent", role_id="child")
    key = world.assign("child", "excluded", identity_id="dev")
    world.assign("child", "excluded", role_id="blocked")
    world.assign("blocked", identity_id="lead")
    world.work()
    assert world.members("child") == world.members("parent") == {"boss"}
    world.end(key)
    world.work()
    assert world.members("parent") == {"boss", "dev"}


def test_hr_changes_move_people_between_roles(world):
    world.role("eng")
    world.role("fin")
    world.rule("eng", dept("Eng"))
    world.rule("fin", dept("Finance"))
    world.work()
    world.load(STAFF[3] | {"department": "Finance"})
    world.work()
    assert "dev" not in world.members("eng")
    assert "dev" in world.members("fin")


def test_only_affected_roles_are_queued(world):
    world.role("eng")
    world.role("levels")
    world.rule("eng", dept("Eng"))
    world.rule("levels", {"attr": "job_level", "op": "gte", "value": 5})
    world.work()
    world.load(STAFF[3] | {"job_level": 5})
    assert [j["role_id"] for j in world.sql("SELECT role_id FROM recompute_job")] == ["levels"]
    assert world.load(STAFF[0])["written"] == 0


def test_leaver_loses_access_at_once_and_a_rehire_starts_clean(world):
    world.role("r1")
    world.assign("r1", identity_id="ana")
    world.assign("r1", "excluded", identity_id="raj")
    world.work()
    world.load(STAFF[4] | {"status": "inactive"}, STAFF[5] | {"status": "inactive"})
    assert world.members("r1") == set()  # before the worker runs
    world.call("ana", "GET", "/roles", expect=401)
    world.work()
    world.load(STAFF[4], STAFF[5])
    world.work()
    assert world.members("r1") == set()
    left = world.call("boss", "GET", "/roles/r1")["assignments"]
    assert {(a["relation"], a["holder_identity_id"]) for a in left} == {
        ("owner", "boss"),
        ("excluded", "raj"),
    }


def test_joiner_matches_existing_rules(world):
    world.role("eng")
    world.rule("eng", dept("Eng"))
    world.work()
    world.load(person("new", department="Eng"))
    world.work()
    assert "new" in world.members("eng")


# --- held removals ---------------------------------------------------------


def held_role(world):
    world.role("eng")
    world.rule("eng", dept("Eng"))
    world.work()
    world.rule("eng", dept("IT"))
    world.work()
    return world.call("boss", "GET", "/roles/eng")


def test_large_removal_waits_for_approval(world):
    role = held_role(world)
    assert role["state"] == "held"
    assert (role["hold_removals"], role["hold_total"]) == (3, 3)
    assert world.members("eng") == {"boss", "lead", "dev"}
    url, right = "/roles/eng/release-hold", {"hold_hash": role["hold_hash"]}
    world.call("dev", "POST", url, right, 403)
    world.call("boss", "POST", url, {"hold_hash": "other"}, 409)
    world.call("boss", "POST", url, right)
    world.work()
    assert world.members("eng") == {"admin"}
    assert world.state("eng") == "current"


def test_approval_covers_only_the_members_reviewed(world):
    role = held_role(world)
    world.call("boss", "POST", "/roles/eng/release-hold", {"hold_hash": role["hold_hash"]})
    # Someone else becomes part of the removal before the worker gets to it.
    world.sql("INSERT INTO effective_member VALUES ('eng', 'raj', 'rule', '1', 'infinity')")
    world.work()
    assert world.state("eng") == "held"
    assert "raj" in world.members("eng")


def test_deliberate_removals_pass_through_a_hold(world):
    held_role(world)
    world.assign("eng", "excluded", identity_id="dev")
    world.work()
    assert world.state("eng") == "held"
    assert world.members("eng") == {"boss", "lead"}


def test_fixing_the_rule_clears_the_hold(world):
    held_role(world)
    world.rule("eng", dept("Eng"))
    world.work()
    assert world.state("eng") == "current"
    assert world.members("eng") == {"boss", "lead", "dev"}


# --- worker ----------------------------------------------------------------


def test_many_changes_become_one_calculation(world):
    world.role("r1")
    for i in ("dev", "ana", "raj"):
        world.assign("r1", identity_id=i)
    assert world.work() == 1


def test_a_failing_role_retries_then_stops_without_blocking_others(world, monkeypatch):
    world.role("bad")
    world.role("good")
    real = worker.recompute

    def flaky(conn, role_id, *args):
        if role_id == "bad":
            raise RuntimeError("boom")
        return real(conn, role_id, *args)

    monkeypatch.setattr(worker, "recompute", flaky)
    for _ in range(6):
        world.work()
        world.sql("UPDATE recompute_job SET run_after = now()")
    assert world.state("good") == "current"
    assert world.state("bad") == "failed"
    jobs = world.sql("SELECT attempts, last_error FROM recompute_job")
    assert jobs == [{"attempts": 5, "last_error": "boom"}]
    monkeypatch.undo()
    world.assign("bad", identity_id="dev")
    world.work()
    assert world.state("bad") == "current"


def test_several_workers_agree(world):
    for n in range(8):
        world.role(f"r{n}")
        world.rule(f"r{n}", dept("Eng"))
        if n:
            world.assign(f"r{n}", role_id=f"r{n - 1}")
    world.assign("r0", identity_id="ana")
    with ThreadPoolExecutor(4) as threads:
        list(threads.map(lambda _: world.work(), range(4)))
    assert all("ana" in world.members(f"r{n}") for n in range(8))


def test_audit_cannot_be_changed(world):
    for statement in ("DELETE FROM audit_event", "UPDATE audit_event SET actor = 'x'"):
        with pytest.raises(psycopg.errors.RaiseException):
            world.sql(statement)
