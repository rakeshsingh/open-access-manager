"""Imports people, system accounts and agents from the source of truth."""

from psycopg import Connection
from psycopg.types.json import Jsonb

from .db import AppError, audit, emit
from .membership import NORMAL, URGENT

FIELDS = (
    "kind", "name", "email", "status", "manager_id", "sponsor_id",
    "department", "job_family", "job_level", "location",
)  # fmt: skip
RULE_FIELDS = ("manager_id", "department", "job_family", "job_level", "location")


def import_identities(
    conn: Connection, rows: list[dict], actor: str, allow_mass_deactivation: bool = False
) -> dict:
    """Create or replace each identity given. Identities not given are left alone.

    Each row replaces the whole record: a missing field is cleared.
    """
    ids = [r["id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise AppError(422, "The same id appears more than once in the import")

    # One import at a time, so comparisons and foreign keys see stable data.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-import'))")
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS incoming (LIKE identity) ON COMMIT DELETE ROWS")
    conn.execute("DELETE FROM incoming")
    conn.execute(
        "INSERT INTO incoming SELECT id, kind, name, email, status, manager_id, sponsor_id, "
        "department, job_family, job_level, location, now() "
        "FROM jsonb_populate_recordset(NULL::identity, %s)",
        (Jsonb(rows),),
    )

    _reject(
        conn,
        "SELECT n.id FROM incoming n JOIN identity i USING (id) WHERE i.kind <> n.kind",
        "An identity cannot change kind",
    )
    _reject(
        conn,
        "SELECT n.id FROM incoming n WHERE n.kind <> 'person' AND n.sponsor_id IS NULL",
        "System accounts and agents need a sponsor",
    )
    for column, label in (("manager_id", "manager"), ("sponsor_id", "sponsor")):
        _reject(
            conn,
            f"SELECT n.id FROM incoming n WHERE n.{column} IS NOT NULL AND NOT EXISTS ("  # noqa: S608
            f"SELECT 1 FROM incoming p WHERE p.id = n.{column} AND p.kind = 'person') "
            f"AND NOT EXISTS (SELECT 1 FROM identity p WHERE p.id = n.{column} "
            f"AND p.kind = 'person')",
            f"The {label} must be a known person",
        )

    ended = _ids(
        conn,
        "SELECT i.id FROM identity i JOIN incoming n USING (id) "
        "WHERE i.status = 'active' AND n.status = 'inactive'",
    )
    active = conn.execute("SELECT count(*) AS n FROM identity WHERE status = 'active'").fetchone()
    if len(ended) > 10 and len(ended) * 10 > active["n"] and not allow_mass_deactivation:
        raise AppError(
            409,
            f"This import would deactivate {len(ended)} of {active['n']} active identities. "
            "If that is intended, repeat it with allow_mass_deactivation.",
        )

    started = _ids(
        conn,
        "SELECT n.id FROM incoming n LEFT JOIN identity i USING (id) "
        "WHERE n.status = 'active' AND i.status IS DISTINCT FROM 'active'",
    )
    changed_fields = [
        f
        for f in RULE_FIELDS
        if conn.execute(
            f"SELECT 1 FROM incoming n JOIN identity i USING (id) "  # noqa: S608
            f"WHERE n.{f} IS DISTINCT FROM i.{f} LIMIT 1"
        ).fetchone()
    ]
    differs = " OR ".join(f"identity.{f} IS DISTINCT FROM excluded.{f}" for f in FIELDS)
    assign = ", ".join(f"{f} = excluded.{f}" for f in FIELDS)
    written = [
        r["id"]
        for r in conn.execute(
            f"INSERT INTO identity SELECT * FROM incoming "  # noqa: S608
            f"ON CONFLICT (id) DO UPDATE SET {assign}, updated_at = now() WHERE {differs} "
            f"RETURNING id"
        )
    ]

    # Someone who leaves loses named grants and ownership for good, so a rehire
    # starts clean. Exclusions stay.
    conn.execute(
        "UPDATE group_assignment SET valid_until = greatest(valid_from, now()), ended_by = %s "
        "WHERE holder_identity_id = ANY(%s) AND relation <> 'excluded' AND valid_until > now()",
        (actor, ended),
    )

    # Recalculate groups that name or contain these identities, and groups whose
    # rules use a field that changed. A joiner can match any rule.
    status_changed = ended + started
    conn.execute(
        "INSERT INTO recompute_job (group_id, cause, priority) "
        "SELECT id, 'identity_import', %s::int FROM access_group r WHERE NOT archived AND ("
        "  EXISTS (SELECT 1 FROM effective_member e "
        "          WHERE e.group_id = r.id AND e.identity_id = ANY(%s))"
        "  OR EXISTS (SELECT 1 FROM group_assignment a "
        "          WHERE a.group_id = r.id AND a.holder_identity_id = ANY(%s))"
        "  OR EXISTS (SELECT 1 FROM group_rule u WHERE u.group_id = r.id AND u.status = 'active' "
        "          AND (u.fields && %s::text[] OR %s)))",
        (
            URGENT if ended else NORMAL,
            status_changed,
            status_changed,
            changed_fields,
            bool(started),
        ),
    )

    ended_set = set(ended)
    for identity_id in written:
        kind = "identity.deactivated" if identity_id in ended_set else "identity.changed"
        emit(conn, kind, identity_id, {})
    if written:
        audit(
            conn, actor, "identities.imported", None,
            received=len(rows), written=len(written), deactivated=ended[:1000],
        )  # fmt: skip
    return {"received": len(rows), "written": len(written), "deactivated": len(ended)}


def _ids(conn: Connection, query: str) -> list[str]:
    return [r["id"] for r in conn.execute(query)]


def _reject(conn: Connection, query: str, message: str) -> None:
    bad = _ids(conn, query)
    if bad:
        more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
        raise AppError(422, f"{message}: {', '.join(bad[:5])}{more}")
