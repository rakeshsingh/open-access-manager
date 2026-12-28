"""Database connections, migrations, and small shared writes."""

from importlib import resources

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


class AppError(Exception):
    """An error that is safe to show to the caller."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def make_pool(url: str, max_size: int = 10) -> ConnectionPool:
    return ConnectionPool(
        url, min_size=1, max_size=max_size, open=True, kwargs={"row_factory": dict_row}
    )


def migrate(conn: Connection) -> list[str]:
    """Apply migrations that have not run yet, in file order."""
    applied = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-migrate'))")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migration (name text PRIMARY KEY)")
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migration")}
        files = resources.files("oam") / "migrations"
        for f in sorted(files.iterdir(), key=lambda p: p.name):
            if f.name.endswith(".sql") and f.name not in done:
                conn.execute(f.read_text())
                conn.execute("INSERT INTO schema_migration VALUES (%s)", (f.name,))
                applied.append(f.name)
    return applied


def audit(conn: Connection, actor: str, action: str, group_id: str | None, **detail) -> None:
    conn.execute(
        "INSERT INTO audit_event (actor, action, group_id, detail) VALUES (%s, %s, %s, %s)",
        (actor, action, group_id, Jsonb(detail)),
    )


def emit(conn: Connection, type_: str, subject_id: str, payload: dict) -> None:
    conn.execute(
        "INSERT INTO outbox (type, subject_id, payload) VALUES (%s, %s, %s)",
        (type_, subject_id, Jsonb(payload)),
    )
