"""Read-only queries behind the API and the web screens."""

from psycopg import Connection

_OPEN_END = "nullif({}, 'infinity')"  # Python cannot represent an infinite timestamp

ROLE_LIST = """
SELECT r.id, r.name, r.description, r.risk_tier, r.archived, r.computed_at, r.hold_hash,
  r.hold_removals, r.hold_total,
  (SELECT count(*) FROM current_member m WHERE m.role_id = r.id) AS members,
  EXISTS (SELECT 1 FROM role_rule u WHERE u.role_id = r.id AND u.status = 'active') AS has_rule,
  EXISTS (SELECT 1 FROM role_rule u WHERE u.role_id = r.id AND u.status = 'draft') AS has_draft,
  CASE
    WHEN EXISTS (SELECT 1 FROM recompute_job j WHERE j.role_id = r.id AND j.failed) THEN 'failed'
    WHEN EXISTS (SELECT 1 FROM recompute_job j
                 WHERE j.role_id = r.id AND NOT j.failed
                   AND (j.run_after <= now() OR j.attempts > 0)) THEN 'updating'
    WHEN r.hold_hash IS NOT NULL THEN 'held'
    ELSE 'current'
  END AS state
FROM role r
"""


def list_roles(conn: Connection, search: str = "", actor: str | None = None) -> list[dict]:
    """Roles matching the search. With `actor`, only roles they own or maintain."""
    return conn.execute(
        ROLE_LIST + "WHERE NOT r.archived "  # noqa: S608
        "AND (%(q)s = '' OR strpos(lower(r.name || ' ' || r.id), lower(%(q)s)) > 0) "
        "AND (%(actor)s::text IS NULL OR EXISTS (SELECT 1 FROM role_assignment a "
        "  WHERE a.role_id = r.id AND a.relation IN ('owner', 'maintainer') "
        "  AND a.valid_from <= now() AND a.valid_until > now() "
        "  AND (a.holder_identity_id = %(actor)s OR a.holder_role_id IN "
        "    (SELECT role_id FROM current_member WHERE identity_id = %(actor)s)))) "
        "ORDER BY r.name, r.id LIMIT 500",
        {"q": search.strip(), "actor": actor},
    ).fetchall()


def get_role(conn: Connection, role_id: str) -> dict | None:
    return conn.execute(ROLE_LIST + "WHERE r.id = %s", (role_id,)).fetchone()


def list_members(
    conn: Connection, role_id: str, search: str = "", after: str = "", limit: int = 100
) -> list[dict]:
    """Current members with every reason they belong, ordered by ID."""
    return conn.execute(
        f"SELECT i.id, i.name, i.kind, i.department, i.job_family, i.job_level, "  # noqa: S608
        f"{_OPEN_END.format('m.valid_until')} AS valid_until, "
        f"(SELECT jsonb_agg(jsonb_build_object('type', e.source_type, 'source', e.source_id, "
        f"   'role_id', a.holder_role_id, 'role_name', n.name, 'reason', a.reason, "
        f"   'granted_by', a.granted_by) ORDER BY e.source_type, e.source_id) "
        f" FROM effective_member e "
        f" LEFT JOIN role_assignment a ON e.source_type <> 'rule' AND a.id::text = e.source_id "
        f" LEFT JOIN role n ON n.id = a.holder_role_id "
        f" WHERE e.role_id = m.role_id AND e.identity_id = m.identity_id "
        f" AND e.valid_until > now()) AS reasons "
        f"FROM current_member m JOIN identity i ON i.id = m.identity_id "
        f"WHERE m.role_id = %(role)s AND i.id > %(after)s "
        f"AND (%(q)s = '' OR strpos(lower(i.name || ' ' || i.id), lower(%(q)s)) > 0) "
        f"ORDER BY i.id LIMIT %(limit)s",
        {"role": role_id, "after": after, "q": search.strip(), "limit": limit},
    ).fetchall()


def list_assignments(conn: Connection, role_id: str) -> list[dict]:
    """Current and scheduled assignments."""
    return conn.execute(
        f"SELECT a.id::text AS id, a.relation, a.holder_identity_id, a.holder_role_id, "  # noqa: S608
        f"coalesce(i.name, r.name) AS holder_name, coalesce(i.kind, 'role') AS holder_kind, "
        f"i.status = 'inactive' AS inactive, a.valid_from, a.valid_from > now() AS scheduled, "
        f"{_OPEN_END.format('a.valid_until')} AS valid_until, a.reason, a.granted_by "
        f"FROM role_assignment a LEFT JOIN identity i ON i.id = a.holder_identity_id "
        f"LEFT JOIN role r ON r.id = a.holder_role_id "
        f"WHERE a.role_id = %s AND a.valid_until > now() ORDER BY holder_name, a.id",
        (role_id,),
    ).fetchall()


def get_rules(conn: Connection, role_id: str) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT u.version, u.definition, u.status, u.created_by, u.created_at, u.decided_by, "
        "i.name AS author FROM role_rule u LEFT JOIN identity i ON i.id = u.created_by "
        "WHERE u.role_id = %s AND u.status IN ('active', 'draft')",
        (role_id,),
    )
    return {r["status"]: r for r in rows}


def get_identity(conn: Connection, identity_id: str) -> dict | None:
    return conn.execute(
        "SELECT i.*, m.name AS manager_name, s.name AS sponsor_name, s.status AS sponsor_status "
        "FROM identity i LEFT JOIN identity m ON m.id = i.manager_id "
        "LEFT JOIN identity s ON s.id = i.sponsor_id WHERE i.id = %s",
        (identity_id,),
    ).fetchone()


def identity_roles(conn: Connection, identity_id: str) -> list[dict]:
    return conn.execute(
        f"SELECT r.id, r.name, r.risk_tier, "  # noqa: S608
        f"{_OPEN_END.format('m.valid_until')} AS valid_until, "
        f"(SELECT array_agg(DISTINCT e.source_type) FROM effective_member e "
        f" WHERE e.role_id = r.id AND e.identity_id = m.identity_id "
        f" AND e.valid_until > now()) AS sources "
        f"FROM current_member m JOIN role r ON r.id = m.role_id "
        f"WHERE m.identity_id = %s ORDER BY r.name",
        (identity_id,),
    ).fetchall()


def sponsored(conn: Connection, identity_id: str) -> list[dict]:
    return conn.execute(
        "SELECT id, name, kind, status FROM identity WHERE sponsor_id = %s ORDER BY name",
        (identity_id,),
    ).fetchall()


def search_holders(conn: Connection, q: str, limit: int = 20) -> list[dict]:
    return conn.execute(
        "(SELECT id, name, kind FROM identity WHERE status = 'active' "
        " AND strpos(lower(name || ' ' || id), lower(%(q)s)) > 0 ORDER BY name LIMIT %(n)s) "
        "UNION ALL "
        "(SELECT id, name, 'role' FROM role WHERE NOT archived "
        " AND strpos(lower(name || ' ' || id), lower(%(q)s)) > 0 ORDER BY name LIMIT %(n)s)",
        {"q": q.strip(), "n": limit},
    ).fetchall()


def attention(conn: Connection) -> dict[str, list[dict]]:
    """Things a person needs to look at."""
    return {
        "held": conn.execute(
            "SELECT id, name, hold_removals, hold_total FROM role "
            "WHERE hold_hash IS NOT NULL AND approved_removal_hash IS NULL ORDER BY name"
        ).fetchall(),
        "drafts": conn.execute(
            "SELECT r.id, r.name, u.version, i.name AS author FROM role_rule u "
            "JOIN role r ON r.id = u.role_id LEFT JOIN identity i ON i.id = u.created_by "
            "WHERE u.status = 'draft' AND NOT r.archived ORDER BY r.name"
        ).fetchall(),
        "ownerless": conn.execute(
            "SELECT r.id, r.name FROM role r WHERE NOT r.archived AND NOT EXISTS ("
            "  SELECT 1 FROM role_assignment a "
            "  LEFT JOIN current_member m ON m.role_id = a.holder_role_id "
            "  JOIN identity i ON i.id = coalesce(a.holder_identity_id, m.identity_id) "
            "  WHERE a.role_id = r.id AND a.relation = 'owner' AND a.valid_from <= now() "
            "  AND a.valid_until > now() AND i.status = 'active' AND i.kind = 'person') "
            "ORDER BY r.name"
        ).fetchall(),
        "unsponsored": conn.execute(
            "SELECT i.id, i.name, i.kind, s.name AS sponsor_name FROM identity i "
            "JOIN identity s ON s.id = i.sponsor_id "
            "WHERE i.status = 'active' AND i.kind <> 'person' AND s.status = 'inactive' "
            "ORDER BY i.name LIMIT 200"
        ).fetchall(),
        "failed": conn.execute(
            "SELECT DISTINCT r.id, r.name, j.last_error FROM recompute_job j "
            "JOIN role r ON r.id = j.role_id WHERE j.failed ORDER BY r.name"
        ).fetchall(),
    }


def worker_status(conn: Connection) -> dict:
    return conn.execute(
        "SELECT heartbeat_at, coalesce(heartbeat_at > now() - interval '30 seconds', false) "
        "AS alive, (SELECT extract(epoch FROM now() - min(run_after))::int FROM recompute_job "
        "WHERE NOT failed AND run_after <= now()) AS oldest_wait_seconds FROM worker_state"
    ).fetchone()


def recent_audit(conn: Connection, role_id: str, limit: int = 30) -> list[dict]:
    return conn.execute(
        "SELECT e.at, e.actor, coalesce(i.name, e.actor) AS actor_name, e.action, e.detail "
        "FROM audit_event e LEFT JOIN identity i ON i.id = e.actor "
        "WHERE e.role_id = %s ORDER BY e.id DESC LIMIT %s",
        (role_id, limit),
    ).fetchall()


def changes(conn: Connection, after: str, limit: int) -> dict:
    """Outbox rows after a cursor, in an order that never skips a late commit."""
    xid, _, row_id = (after or "0-0").partition("-")
    rows = conn.execute(
        "SELECT xid::text AS xid, id, type, subject_id, payload, created_at FROM outbox "
        "WHERE xid < pg_snapshot_xmin(pg_current_snapshot()) "
        "AND (xid, id) > (%s::xid8, %s::bigint) ORDER BY outbox.xid, id LIMIT %s",
        (xid, row_id, limit),
    ).fetchall()
    cursor = f"{rows[-1]['xid']}-{rows[-1]['id']}" if rows else (after or "0-0")
    events = [
        {
            "id": str(r["id"]),
            "type": r["type"],
            "subject": r["subject_id"],
            "time": r["created_at"],
            "data": r["payload"],
        }
        for r in rows
    ]
    return {"events": events, "cursor": cursor, "more": len(rows) == limit}
