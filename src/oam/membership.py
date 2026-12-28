"""Works out who belongs to a group, and records the difference."""

from datetime import datetime
from typing import Any

from psycopg import Connection, sql

from .db import audit, emit
from .rules import compile_rule

URGENT, NORMAL, BACKGROUND = 0, 5, 9
_STORED = object()


def enqueue(
    conn: Connection,
    group_id: str,
    cause: str,
    run_after: datetime | None = None,
    priority: int = NORMAL,
) -> None:
    """Queue a recalculation in the caller's transaction."""
    conn.execute(
        "INSERT INTO recompute_job (group_id, cause, run_after, priority) "
        "VALUES (%s, %s, coalesce(%s, now()), %s)",
        (group_id, cause, run_after, priority),
    )


def compute_desired(conn: Connection, group_id: str, rule: Any = _STORED) -> None:
    """Fill the temporary table `desired` with the membership the group should have.

    Pass `rule` to try a definition that has not been saved.
    """
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS desired ("
        "identity_id text, source_type text, source_id text, valid_until timestamptz, "
        "PRIMARY KEY (identity_id, source_type, source_id)) ON COMMIT DELETE ROWS"
    )
    conn.execute("DELETE FROM desired")
    group = conn.execute("SELECT archived FROM access_group WHERE id = %s", (group_id,)).fetchone()
    if group is None or group["archived"]:
        return

    version = "preview"
    if rule is _STORED:
        row = conn.execute(
            "SELECT version, definition FROM group_rule WHERE group_id = %s AND status = 'active'",
            (group_id,),
        ).fetchone()
        rule, version = (row["definition"], str(row["version"])) if row else (None, "")
    if rule is not None:
        condition, params, _ = compile_rule(rule)
        conn.execute(
            sql.SQL(
                "INSERT INTO desired SELECT i.id, 'rule', %s, 'infinity' FROM identity i "
                "WHERE i.status = 'active' AND i.kind = 'person' AND {}"
            ).format(condition),
            [version, *params],
        )

    conn.execute(
        "INSERT INTO desired SELECT i.id, 'static', a.id::text, a.valid_until "
        "FROM group_assignment a JOIN identity i ON i.id = a.holder_identity_id "
        "WHERE a.group_id = %s AND a.relation = 'member' AND i.status = 'active' "
        "AND a.valid_from <= now() AND a.valid_until > now()",
        (group_id,),
    )
    # A nested member keeps access only while both the child membership and
    # the nesting itself are valid.
    conn.execute(
        "INSERT INTO desired SELECT m.identity_id, 'nested', a.id::text, "
        "least(m.valid_until, a.valid_until) "
        "FROM group_assignment a JOIN current_member m ON m.group_id = a.holder_group_id "
        "WHERE a.group_id = %s AND a.relation = 'member' "
        "AND a.valid_from <= now() AND a.valid_until > now()",
        (group_id,),
    )
    # Exclusions win, and are applied before parents see this group.
    conn.execute(
        "DELETE FROM desired d USING group_assignment a "
        "WHERE a.group_id = %s AND a.relation = 'excluded' "
        "AND a.valid_from <= now() AND a.valid_until > now() "
        "AND (a.holder_identity_id = d.identity_id OR EXISTS ("
        "SELECT 1 FROM current_member m "
        "WHERE m.group_id = a.holder_group_id AND m.identity_id = d.identity_id))",
        (group_id,),
    )


def preview(conn: Connection, group_id: str, rule: dict | None, sample: int = 20) -> dict:
    """What a rule would change. Saves nothing."""
    with conn.transaction(force_rollback=True):
        compute_desired(conn, group_id, rule)
        added = _names(
            conn,
            "SELECT DISTINCT identity_id FROM desired EXCEPT "
            "SELECT identity_id FROM current_member WHERE group_id = %s",
            group_id,
        )
        removed = _names(
            conn,
            "SELECT identity_id FROM current_member WHERE group_id = %s EXCEPT "
            "SELECT identity_id FROM desired",
            group_id,
        )
        total = conn.execute("SELECT count(DISTINCT identity_id) AS n FROM desired").fetchone()["n"]
    return {
        "total": total,
        "added": len(added),
        "removed": len(removed),
        "added_sample": added[:sample],
        "removed_sample": removed[:sample],
    }


def _names(conn: Connection, ids_query: str, group_id: str) -> list[dict]:
    # ids_query is one of the two constants above, never user input.
    query = f"SELECT id, name FROM identity WHERE id IN ({ids_query}) ORDER BY name, id"  # noqa: S608
    return conn.execute(query, (group_id,)).fetchall()


def _member_ends(conn: Connection, group_id: str) -> dict[str, str]:
    """Each member's ID and when their access ends."""
    rows = conn.execute(
        "SELECT identity_id, max(valid_until)::text AS ends FROM effective_member "
        "WHERE group_id = %s GROUP BY identity_id",
        (group_id,),
    )
    return {r["identity_id"]: r["ends"] for r in rows}


# Members who would lose access because a rule or a nested group stopped matching.
# Expired grants, ended assignments, terminations and named exclusions are
# deliberate, so they are never held back.
_GUARDED = """
SELECT e.identity_id
FROM effective_member e
JOIN identity i ON i.id = e.identity_id AND i.status = 'active'
WHERE e.group_id = %(group)s AND e.valid_until > now()
  AND e.source_type IN ('rule', 'nested')
  AND NOT EXISTS (SELECT 1 FROM desired d WHERE d.identity_id = e.identity_id)
  AND NOT EXISTS (
    SELECT 1 FROM group_assignment a
    WHERE a.group_id = e.group_id AND a.relation = 'excluded'
      AND a.holder_identity_id = e.identity_id
      AND a.valid_from <= now() AND a.valid_until > now())
GROUP BY e.identity_id
"""


def recompute(conn: Connection, group_id: str, guard_min: int, guard_percent: int) -> str:
    """Recalculate one group inside the caller's transaction.

    Returns 'unchanged', 'changed' or 'held'.
    """
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-group'), hashtext(%s))", (group_id,))
    group = conn.execute("SELECT * FROM access_group WHERE id = %s", (group_id,)).fetchone()
    compute_desired(conn, group_id)
    before = _member_ends(conn, group_id)

    lost = conn.execute(
        f"SELECT count(*) AS n, md5(string_agg(identity_id, ',' ORDER BY identity_id)) AS hash "  # noqa: S608
        f"FROM ({_GUARDED}) g",
        {"group": group_id},
    ).fetchone()
    large = lost["n"] > guard_min and lost["n"] * 100 > guard_percent * len(before)
    # Once held, a group stays held until someone decides or nobody would be
    # lost. Otherwise a small edit could shrink the removal below the limit and
    # let the rest through unreviewed.
    held = (
        not group["archived"]
        and (large or (group["hold_hash"] is not None and lost["n"] > 0))
        and lost["hash"] != group["approved_removal_hash"]
    )

    if held:
        # Hold the bulk change, but let deliberate removals through.
        touched = conn.execute(
            f"DELETE FROM effective_member e WHERE e.group_id = %(group)s "  # noqa: S608
            f"AND NOT EXISTS (SELECT 1 FROM desired d WHERE d.identity_id = e.identity_id "
            f"AND d.source_type = e.source_type AND d.source_id = e.source_id) "
            f"AND (e.source_type = 'static' OR (e.identity_id NOT IN ({_GUARDED}) "
            f"AND NOT EXISTS (SELECT 1 FROM desired d WHERE d.identity_id = e.identity_id)))",
            {"group": group_id},
        ).rowcount
        # A changed end date still applies to people who are already members.
        touched += conn.execute(
            "UPDATE effective_member e SET valid_until = d.valid_until FROM desired d "
            "WHERE e.group_id = %s AND e.identity_id = d.identity_id "
            "AND e.source_type = d.source_type AND e.source_id = d.source_id "
            "AND e.valid_until <> d.valid_until",
            (group_id,),
        ).rowcount
        conn.execute(
            "UPDATE access_group SET computed_at = now(), hold_hash = %s, hold_removals = %s, "
            "hold_total = %s, approved_removal_hash = NULL WHERE id = %s",
            (lost["hash"], lost["n"], len(before), group_id),
        )
        if group["hold_hash"] != lost["hash"]:
            audit(conn, "system", "removal.held", group_id, removals=lost["n"], total=len(before))
    else:
        touched = conn.execute(
            "DELETE FROM effective_member e WHERE e.group_id = %s AND NOT EXISTS ("
            "SELECT 1 FROM desired d WHERE d.identity_id = e.identity_id "
            "AND d.source_type = e.source_type AND d.source_id = e.source_id)",
            (group_id,),
        ).rowcount
        touched += conn.execute(
            "INSERT INTO effective_member "
            "SELECT %s, identity_id, source_type, source_id, valid_until FROM desired "
            "ON CONFLICT (group_id, identity_id, source_type, source_id) "
            "DO UPDATE SET valid_until = excluded.valid_until "
            "WHERE effective_member.valid_until <> excluded.valid_until",
            (group_id,),
        ).rowcount
        conn.execute(
            "UPDATE access_group SET computed_at = now(), hold_hash = NULL, hold_removals = NULL, "
            "hold_total = NULL, approved_removal_hash = NULL WHERE id = %s",
            (group_id,),
        )

    if touched:
        after = _member_ends(conn, group_id)
        added = sorted(after.keys() - before.keys())
        removed = sorted(before.keys() - after.keys())
        # Members who stay, but whose access now ends at a different time.
        changed = sorted(i for i in after.keys() & before.keys() if after[i] != before[i])
        if added or removed or changed:
            detail = {"added": added, "removed": removed, "end_changed": changed}
            emit(conn, "group.members_changed", group_id, detail)
        if added or removed:
            audit(
                conn, "system", "members.changed", group_id, added=len(added), removed=len(removed)
            )
        # Groups that contain or exclude this one depend on its members.
        conn.execute(
            "INSERT INTO recompute_job (group_id, cause, priority) "
            "SELECT DISTINCT group_id, 'nested_group_changed', %s::int FROM group_assignment "
            "WHERE holder_group_id = %s AND relation IN ('member', 'excluded') "
            "AND valid_until > now()",
            (NORMAL, group_id),
        )
    return "held" if held else "changed" if touched else "unchanged"
