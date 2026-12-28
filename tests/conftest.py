import os

import pytest
from fastapi.testclient import TestClient

from oam import auth, worker
from oam.app import create_app
from oam.cli import bootstrap
from oam.config import Settings
from oam.db import make_pool, migrate
from oam.identities import import_identities

URL = os.environ.get("OAM_TEST_DATABASE_URL")
SECRET, TOKEN = "s" * 40, "t" * 40


@pytest.fixture(scope="session")
def pool():
    if not URL or "test" not in URL.rsplit("/", 1)[-1]:
        pytest.exit("Set OAM_TEST_DATABASE_URL to a database whose name contains 'test'", 2)
    pool = make_pool(URL)
    with pool.connection() as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    with pool.connection() as conn:
        assert migrate(conn) == ["001_initial.sql", "002_role_review.sql", "003_role_to_group.sql"]
        assert migrate(conn) == []
    yield pool
    pool.close()


def person(id_, **extra):
    return {"id": id_, "kind": "person", "name": id_.title(), "status": "active"} | extra


STAFF = [
    person("admin", department="IT"),
    person("boss", department="Eng", job_family="software", job_level=8),
    person("lead", department="Eng", job_family="software", job_level=6, manager_id="boss"),
    person("dev", department="Eng", job_family="software", job_level=4, manager_id="lead"),
    person("ana", department="Finance", job_family="accounting", job_level=5, manager_id="boss"),
    person("raj", department="Finance", job_family="accounting", job_level=7, manager_id="boss"),
    {"id": "bot", "kind": "agent", "name": "Bot", "status": "active", "sponsor_id": "ana"},
    {"id": "etl", "kind": "system", "name": "Etl", "status": "active", "sponsor_id": "raj"},
]


class World:
    """A small company with the API, a database and a worker run on demand."""

    def __init__(self, pool, client, settings):
        self.pool, self.client, self.settings = pool, client, settings

    def sql(self, query, args=None):
        with self.pool.connection() as conn:
            cur = conn.execute(query, args)
            return cur.fetchall() if cur.description else None

    def work(self):
        return worker.drain(self.pool, self.settings)

    def call(self, who, method, path, body=None, expect=None):
        headers = {"Authorization": f"Bearer {TOKEN}"} if who == "service" else {}
        self.client.cookies.clear()
        if who not in ("service", None):
            self.client.cookies.set(auth.COOKIE, auth.make_session(SECRET, who))
        r = self.client.request(method, "/api/v1" + path, json=body, headers=headers)
        ok = r.status_code < 300 if expect is None else r.status_code == expect
        assert ok, f"{method} {path} as {who}: {r.status_code} {r.text}"
        return r.json() if r.content else None

    def load(self, *changes, **options):
        body = {"identities": list(changes)} | options
        return self.call("service", "POST", "/identities/import", body)

    def group(self, id_, owner="boss", risk="low"):
        body = {"id": id_, "name": id_.title(), "risk_tier": risk, "owner_id": owner}
        self.call("admin", "POST", "/groups", body)

    def rule(self, group, definition, who="boss", expect=None):
        body = {"definition": definition}
        return self.call(who, "PUT", f"/groups/{group}/rule", body, expect)

    def assign(self, group, relation="member", who="boss", expect=None, **body):
        body = {"relation": relation} | body
        return self.call(who, "POST", f"/groups/{group}/assignments", body, expect).get("id")

    def end(self, key, who="boss", expect=None):
        return self.call(who, "POST", f"/assignments/{key}/end", expect=expect)

    def members(self, group):
        rows = self.sql("SELECT identity_id FROM current_member WHERE group_id = %s", (group,))
        return {r["identity_id"] for r in rows}

    def state(self, group):
        return self.call("admin", "GET", f"/groups/{group}")["state"]

    def pass_time(self, group, key, started_only=False):
        """Pretend an assignment has started, or ended, and its jobs are due."""
        self.sql(
            "UPDATE group_assignment SET valid_from = now() - interval '1 hour', valid_until = "
            "CASE WHEN %s THEN valid_until ELSE now() - interval '1 second' END "
            "WHERE id::text = %s",
            (started_only, key),
        )
        self.sql("UPDATE recompute_job SET run_after = now() WHERE group_id = %s", (group,))


@pytest.fixture
def world(pool):
    with pool.connection() as conn:
        # The audit trigger refuses TRUNCATE, so lift it only for test cleanup.
        conn.execute("ALTER TABLE audit_event DISABLE TRIGGER USER")
        conn.execute(
            "TRUNCATE identity, access_group, group_rule, group_assignment, effective_member, "
            "recompute_job, outbox, audit_event"
        )
        conn.execute("ALTER TABLE audit_event ENABLE TRIGGER USER")
        import_identities(conn, [r.copy() for r in STAFF], "test")
        bootstrap(conn, "admin")
    settings = Settings(URL, "dev", SECRET, TOKEN, guard_min=2, guard_percent=50)
    with TestClient(create_app(settings)) as client:
        w = World(pool, client, settings)
        w.work()
        yield w
