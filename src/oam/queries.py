"""Read-only queries behind the API and the web screens."""

from datetime import datetime

from psycopg import Connection, sql

_OPEN_END = "nullif({}, 'infinity')"  # Python cannot represent an infinite timestamp

GROUP_LIST = """
SELECT r.id, r.name, r.description, r.risk_tier, r.archived, r.computed_at, r.hold_hash,
  r.hold_removals, r.hold_total, r.reviewed_at,
  coalesce((SELECT name FROM identity i WHERE i.id = r.reviewed_by), r.reviewed_by) AS reviewed_by,
  (SELECT count(*) FROM current_member m WHERE m.group_id = r.id) AS members,
  EXISTS (SELECT 1 FROM group_rule u WHERE u.group_id = r.id AND u.status = 'active') AS has_rule,
  EXISTS (SELECT 1 FROM group_rule u WHERE u.group_id = r.id AND u.status = 'draft') AS has_draft,
  CASE
    WHEN EXISTS (SELECT 1 FROM recompute_job j WHERE j.group_id = r.id AND j.failed) THEN 'failed'
    WHEN EXISTS (SELECT 1 FROM recompute_job j
                 WHERE j.group_id = r.id AND NOT j.failed
                   AND (j.run_after <= now() OR j.attempts > 0)) THEN 'updating'
    WHEN r.hold_hash IS NOT NULL THEN 'held'
    ELSE 'current'
  END AS state
FROM access_group r
"""


def list_groups(conn: Connection, search: str = "", actor: str | None = None) -> list[dict]:
    """Groups matching the search. With `actor`, only groups they own or maintain."""
    return conn.execute(
        GROUP_LIST + "WHERE NOT r.archived "  # noqa: S608
        "AND (%(q)s = '' OR strpos(lower(r.name || ' ' || r.id), lower(%(q)s)) > 0) "
        "AND (%(actor)s::text IS NULL OR EXISTS (SELECT 1 FROM group_assignment a "
        "  WHERE a.group_id = r.id AND a.relation IN ('owner', 'maintainer') "
        "  AND a.valid_from <= now() AND a.valid_until > now() "
        "  AND (a.holder_identity_id = %(actor)s OR a.holder_group_id IN "
        "    (SELECT group_id FROM current_member WHERE identity_id = %(actor)s)))) "
        "ORDER BY r.name, r.id LIMIT 500",
        {"q": search.strip(), "actor": actor},
    ).fetchall()


def your_groups(conn: Connection, actor: str, search: str = "") -> list[dict]:
    """Groups someone owns, maintains or created, and which of those apply.

    Creating a group gives no rights over it, so check `owner` or `maintainer` for that.
    """
    holds = (
        "EXISTS (SELECT 1 FROM group_assignment a WHERE a.group_id = r.id AND a.relation = '{}' "
        "AND a.valid_from <= now() AND a.valid_until > now() "
        "AND (a.holder_identity_id = %(actor)s OR a.holder_group_id IN "
        "(SELECT group_id FROM current_member WHERE identity_id = %(actor)s)))"
    )
    return conn.execute(
        "SELECT l.*, p.owner, p.maintainer, p.creator "  # noqa: S608
        f"FROM (SELECT r.id, {holds.format('owner')} AS owner, "
        f"  {holds.format('maintainer')} AS maintainer, r.created_by = %(actor)s AS creator "
        "  FROM access_group r WHERE NOT r.archived "
        "  AND (%(q)s = '' OR strpos(lower(r.name || ' ' || r.id), lower(%(q)s)) > 0)) p "
        f"JOIN ({GROUP_LIST}) l ON l.id = p.id WHERE p.owner OR p.maintainer OR p.creator "
        "ORDER BY l.name, l.id LIMIT 500",
        {"q": search.strip(), "actor": actor},
    ).fetchall()


def get_group(conn: Connection, group_id: str) -> dict | None:
    return conn.execute(GROUP_LIST + "WHERE r.id = %s", (group_id,)).fetchone()


def members_hash(conn: Connection, group_id: str) -> str:
    """Identifies exactly who is in a group now, so a review covers what was on screen."""
    return conn.execute(
        "SELECT md5(coalesce(string_agg(identity_id, ' ' ORDER BY identity_id), '')) AS h "
        "FROM current_member WHERE group_id = %s",
        (group_id,),
    ).fetchone()["h"]


MEMBER_FILTERS = {
    "all": "true",
    "limited": "m.valid_until < 'infinity'",
    "named": "EXISTS (SELECT 1 FROM effective_member f WHERE f.group_id = m.group_id "
    "AND f.identity_id = m.identity_id AND f.valid_until > now() AND f.source_type = 'static')",
    "rule": "EXISTS (SELECT 1 FROM effective_member f WHERE f.group_id = m.group_id "
    "AND f.identity_id = m.identity_id AND f.valid_until > now() AND f.source_type = 'rule')",
    "nested": "EXISTS (SELECT 1 FROM effective_member f WHERE f.group_id = m.group_id "
    "AND f.identity_id = m.identity_id AND f.valid_until > now() AND f.source_type = 'nested')",
}


def list_members(
    conn: Connection, group_id: str, search: str = "", after: str = "", limit: int = 100,
    show: str = "all",
) -> list[dict]:  # fmt: skip
    """Current members with every reason they belong, ordered by ID."""
    rows = conn.execute(
        f"SELECT i.id, i.name, i.kind, i.department, i.job_family, i.job_level, "  # noqa: S608
        f"{_OPEN_END.format('m.valid_until')} AS valid_until, "
        f"(SELECT jsonb_agg(jsonb_build_object('type', e.source_type, 'source', e.source_id, "
        f"   'group_id', a.holder_group_id, 'group_name', n.name, 'reason', a.reason, "
        f"   'granted_by', coalesce(g.name, a.granted_by), 'valid_from', a.valid_from, "
        f"   'valid_until', {_OPEN_END.format('e.valid_until')}) "
        f"   ORDER BY e.source_type, e.source_id) "
        f" FROM effective_member e "
        f" LEFT JOIN group_assignment a ON e.source_type <> 'rule' AND a.id::text = e.source_id "
        f" LEFT JOIN access_group n ON n.id = a.holder_group_id "
        f" LEFT JOIN identity g ON g.id = a.granted_by "
        f" WHERE e.group_id = m.group_id AND e.identity_id = m.identity_id "
        f" AND e.valid_until > now()) AS reasons "
        f"FROM current_member m JOIN identity i ON i.id = m.identity_id "
        f"WHERE m.group_id = %(group)s AND i.id > %(after)s AND {MEMBER_FILTERS[show]} "
        f"AND (%(q)s = '' OR strpos(lower(i.name || ' ' || i.id), lower(%(q)s)) > 0) "
        f"ORDER BY i.id LIMIT %(limit)s",
        {"group": group_id, "after": after, "q": search.strip(), "limit": limit},
    ).fetchall()
    for row in rows:
        for reason in row["reasons"]:
            for key in ("valid_from", "valid_until"):  # JSON carries dates as text
                if reason[key]:
                    reason[key] = datetime.fromisoformat(reason[key])
    return rows


def member_counts(conn: Connection, group_id: str) -> dict[str, int]:
    """How many members each filter would show."""
    columns = ", ".join(f"count(*) FILTER (WHERE {c}) AS {n}" for n, c in MEMBER_FILTERS.items())
    return conn.execute(
        f"SELECT {columns} FROM current_member m WHERE m.group_id = %s",  # noqa: S608
        (group_id,),
    ).fetchone()


def ending_soon(conn: Connection, actor: str | None, days: int = 14) -> list[dict]:
    """Named memberships about to end. With `actor`, only in groups they manage."""
    return conn.execute(
        "SELECT a.id::text AS id, a.group_id, r.name AS group_name, r.risk_tier, "
        "a.holder_identity_id, a.holder_group_id, coalesce(i.name, h.name) AS holder_name, "
        "coalesce(i.kind, 'group') AS holder_kind, a.valid_from, a.valid_until "
        "FROM group_assignment a JOIN access_group r ON r.id = a.group_id AND NOT r.archived "
        "LEFT JOIN identity i ON i.id = a.holder_identity_id "
        "LEFT JOIN access_group h ON h.id = a.holder_group_id "
        "WHERE a.relation = 'member' AND a.valid_from <= now() AND a.valid_until > now() "
        "AND a.valid_until < now() + make_interval(days => %(days)s) "
        "AND (%(actor)s::text IS NULL OR EXISTS (SELECT 1 FROM group_assignment o "
        "  WHERE o.group_id = r.id AND o.relation IN ('owner', 'maintainer') "
        "  AND o.valid_from <= now() AND o.valid_until > now() "
        "  AND (o.holder_identity_id = %(actor)s OR o.holder_group_id IN "
        "    (SELECT group_id FROM current_member WHERE identity_id = %(actor)s)))) "
        "ORDER BY a.valid_until LIMIT 50",
        {"actor": actor, "days": days},
    ).fetchall()


def list_identities(conn: Connection, search: str, kind: str, after: str, limit: int) -> list[dict]:
    return conn.execute(
        "SELECT i.id, i.name, i.kind, i.status, i.department, i.job_family, i.job_level, "
        "s.name AS sponsor_name, s.status AS sponsor_status, "
        "(SELECT count(*) FROM current_member m WHERE m.identity_id = i.id) AS groups "
        "FROM identity i LEFT JOIN identity s ON s.id = i.sponsor_id "
        "WHERE (%(kind)s = 'all' OR i.kind = %(kind)s) AND i.id > %(after)s "
        "AND (%(q)s = '' OR strpos(lower(concat_ws(' ', i.name, i.id, i.email)), lower(%(q)s)) > 0)"
        " ORDER BY i.id LIMIT %(limit)s",
        {"q": search.strip(), "kind": kind, "after": after, "limit": limit},
    ).fetchall()


def attribute_values(conn: Connection, attribute: str) -> list:
    """Distinct values of one rule attribute. The caller checks the name."""
    column = sql.Identifier(attribute)
    query = sql.SQL(
        "SELECT DISTINCT {c} AS v FROM identity "
        "WHERE {c} IS NOT NULL AND kind = 'person' AND status = 'active' ORDER BY v LIMIT 500"
    ).format(c=column)
    return [r["v"] for r in conn.execute(query)]


def list_assignments(conn: Connection, group_id: str) -> list[dict]:
    """Current and scheduled assignments."""
    return conn.execute(
        f"SELECT a.id::text AS id, a.relation, a.holder_identity_id, a.holder_group_id, "  # noqa: S608
        f"coalesce(i.name, r.name) AS holder_name, coalesce(i.kind, 'group') AS holder_kind, "
        f"i.status = 'inactive' AS inactive, a.valid_from, a.valid_from > now() AS scheduled, "
        f"{_OPEN_END.format('a.valid_until')} AS valid_until, a.reason, a.granted_by "
        f"FROM group_assignment a LEFT JOIN identity i ON i.id = a.holder_identity_id "
        f"LEFT JOIN access_group r ON r.id = a.holder_group_id "
        f"WHERE a.group_id = %s AND a.valid_until > now() ORDER BY holder_name, a.id",
        (group_id,),
    ).fetchall()


def get_rules(conn: Connection, group_id: str) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT u.version, u.definition, u.status, u.created_by, u.created_at, u.decided_by, "
        "i.name AS author FROM group_rule u LEFT JOIN identity i ON i.id = u.created_by "
        "WHERE u.group_id = %s AND u.status IN ('active', 'draft')",
        (group_id,),
    )
    return {r["status"]: r for r in rows}


def get_identity(conn: Connection, identity_id: str) -> dict | None:
    return conn.execute(
        "SELECT i.*, m.name AS manager_name, s.name AS sponsor_name, s.status AS sponsor_status "
        "FROM identity i LEFT JOIN identity m ON m.id = i.manager_id "
        "LEFT JOIN identity s ON s.id = i.sponsor_id WHERE i.id = %s",
        (identity_id,),
    ).fetchone()


def identity_groups(conn: Connection, identity_id: str) -> list[dict]:
    return conn.execute(
        f"SELECT r.id, r.name, r.risk_tier, "  # noqa: S608
        f"{_OPEN_END.format('m.valid_until')} AS valid_until, "
        f"(SELECT min(a.valid_from) FROM effective_member e "
        f" JOIN group_assignment a ON a.id::text = e.source_id AND e.source_type <> 'rule' "
        f" WHERE e.group_id = r.id AND e.identity_id = m.identity_id "
        f" AND e.valid_until = m.valid_until) AS valid_from, "
        f"(SELECT array_agg(DISTINCT e.source_type) FROM effective_member e "
        f" WHERE e.group_id = r.id AND e.identity_id = m.identity_id "
        f" AND e.valid_until > now()) AS sources "
        f"FROM current_member m JOIN access_group r ON r.id = m.group_id "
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
        "(SELECT id, name, 'group' FROM access_group WHERE NOT archived "
        " AND strpos(lower(name || ' ' || id), lower(%(q)s)) > 0 ORDER BY name LIMIT %(n)s)",
        {"q": q.strip(), "n": limit},
    ).fetchall()


def attention(conn: Connection) -> dict[str, list[dict]]:
    """Things a person needs to look at."""
    return {
        "held": conn.execute(
            "SELECT id, name, hold_removals, hold_total FROM access_group "
            "WHERE hold_hash IS NOT NULL AND approved_removal_hash IS NULL ORDER BY name"
        ).fetchall(),
        "drafts": conn.execute(
            "SELECT r.id, r.name, u.version, i.name AS author FROM group_rule u "
            "JOIN access_group r ON r.id = u.group_id LEFT JOIN identity i ON i.id = u.created_by "
            "WHERE u.status = 'draft' AND NOT r.archived ORDER BY r.name"
        ).fetchall(),
        "ownerless": conn.execute(
            "SELECT r.id, r.name FROM access_group r WHERE NOT r.archived AND NOT EXISTS ("
            "  SELECT 1 FROM group_assignment a "
            "  LEFT JOIN current_member m ON m.group_id = a.holder_group_id "
            "  JOIN identity i ON i.id = coalesce(a.holder_identity_id, m.identity_id) "
            "  WHERE a.group_id = r.id AND a.relation = 'owner' AND a.valid_from <= now() "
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
            "JOIN access_group r ON r.id = j.group_id WHERE j.failed ORDER BY r.name"
        ).fetchall(),
    }


def worker_status(conn: Connection) -> dict:
    return conn.execute(
        "SELECT heartbeat_at, coalesce(heartbeat_at > now() - interval '30 seconds', false) "
        "AS alive, (SELECT extract(epoch FROM now() - min(run_after))::int FROM recompute_job "
        "WHERE NOT failed AND run_after <= now()) AS oldest_wait_seconds FROM worker_state"
    ).fetchone()


def recent_audit(conn: Connection, group_id: str, limit: int = 100) -> list[dict]:
    return conn.execute(
        "SELECT e.at, e.actor, coalesce(i.name, e.actor) AS actor_name, e.action, e.detail, "
        "coalesce(h.name, r.name, e.detail->>'holder') AS holder_name "
        "FROM audit_event e LEFT JOIN identity i ON i.id = e.actor "
        "LEFT JOIN identity h ON h.id = e.detail->>'holder' "
        "  AND coalesce(e.detail->>'holder_type', '') NOT IN ('group', 'role') "
        "LEFT JOIN access_group r ON r.id = e.detail->>'holder' "
        "WHERE e.group_id = %s ORDER BY e.id DESC LIMIT %s",
        (group_id, limit),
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
