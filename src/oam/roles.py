"""Role changes: every function checks who is asking, and records what they did."""

import re
from datetime import UTC, datetime

from psycopg import Connection
from psycopg.types.json import Jsonb

from . import queries
from .db import AppError, audit, emit
from .membership import URGENT, enqueue
from .rules import RuleError, compile_rule, managers_in

ADMIN_ROLE = "oam-admins"
RELATIONS = ("owner", "maintainer", "member", "excluded")
VALID_NOW = "valid_from <= now() AND valid_until > now()"


# --- who may do what -------------------------------------------------------


def is_admin(conn: Connection, actor: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM current_member WHERE role_id = %s AND identity_id = %s",
            (ADMIN_ROLE, actor),
        ).fetchone()
    )


def powers(conn: Connection, role_id: str, actor: str) -> dict:
    """What this person may do to this role."""
    held = {
        r["relation"]
        for r in conn.execute(
            f"SELECT DISTINCT relation FROM role_assignment "  # noqa: S608
            f"WHERE role_id = %s AND relation IN ('owner', 'maintainer') AND {VALID_NOW} "
            f"AND (holder_identity_id = %s OR holder_role_id IN "
            f"(SELECT role_id FROM current_member WHERE identity_id = %s))",
            (role_id, actor, actor),
        )
    }
    manage = "owner" in held or is_admin(conn, actor)
    return {"manage": manage, "edit_members": manage or "maintainer" in held}


def _need(conn: Connection, role_id: str, actor: str, power: str) -> dict:
    """Check permission and return the role, locked against archiving."""
    role = conn.execute("SELECT * FROM role WHERE id = %s FOR SHARE", (role_id,)).fetchone()
    if role is None:
        raise AppError(404, "Role not found")
    if not powers(conn, role_id, actor)[power]:
        who = "an owner" if power == "manage" else "an owner or maintainer"
        raise AppError(403, f"Only {who} of this role can do that")
    if role["archived"]:
        raise AppError(409, "This role is archived")
    return role


# --- roles -----------------------------------------------------------------


def create_role(
    conn: Connection, actor: str, role_id: str, name: str, risk_tier: str,
    owner_id: str, description: str = "",
) -> None:  # fmt: skip
    if not is_admin(conn, actor):
        raise AppError(403, "Only a platform admin can create roles")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", role_id):
        raise AppError(422, "Role ID needs 2 to 63 lowercase letters, digits or hyphens")
    if conn.execute("SELECT 1 FROM role WHERE id = %s", (role_id,)).fetchone():
        raise AppError(409, "A role with this ID already exists")
    _need_person(conn, owner_id, "owner")
    insert_role(conn, actor, role_id, name, risk_tier, owner_id, description)


def insert_role(
    conn: Connection, actor: str, role_id: str, name: str, risk_tier: str,
    owner_id: str, description: str = "",
) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO role (id, name, description, risk_tier, created_by) "
        "VALUES (%s, %s, %s, %s, %s)",
        (role_id, name, description, risk_tier, actor),
    )
    conn.execute(
        "INSERT INTO role_assignment (role_id, relation, holder_identity_id, granted_by, reason) "
        "VALUES (%s, 'owner', %s, %s, 'First owner')",
        (role_id, owner_id, actor),
    )
    audit(conn, actor, "role.created", role_id, name=name, risk_tier=risk_tier, owner=owner_id)
    emit(conn, "role.changed", role_id, {})
    enqueue(conn, role_id, "role_created")


def archive_role(conn: Connection, actor: str, role_id: str) -> None:
    if role_id == ADMIN_ROLE:
        raise AppError(409, "The admin role cannot be archived")
    _need(conn, role_id, actor, "manage")
    used = conn.execute(
        "SELECT r.name FROM role_assignment a JOIN role r ON r.id = a.role_id "
        "WHERE a.holder_role_id = %s AND a.valid_until > now() AND NOT r.archived LIMIT 1",
        (role_id,),
    ).fetchone()
    if used:
        raise AppError(409, f"This role is still used by '{used['name']}'. Remove it there first")
    conn.execute("UPDATE role SET archived = true WHERE id = %s", (role_id,))
    audit(conn, actor, "role.archived", role_id)
    emit(conn, "role.archived", role_id, {})
    enqueue(conn, role_id, "role_archived", priority=URGENT)


def review_members(conn: Connection, actor: str, role_id: str, members_hash: str) -> None:
    """Record that an owner checked the members and they still need the role."""
    _need(conn, role_id, actor, "manage")
    role = queries.get_role(conn, role_id)
    if role["state"] != "current":
        raise AppError(409, "The members are still changing. Review them once that is finished")
    if queries.members_hash(conn, role_id) != members_hash:
        raise AppError(
            409, "The members changed since you opened this page. Reload and check again"
        )
    conn.execute(
        "UPDATE role SET reviewed_at = now(), reviewed_by = %s WHERE id = %s", (actor, role_id)
    )
    audit(conn, actor, "members.reviewed", role_id, members=role["members"])


# --- rules -----------------------------------------------------------------


def check_rule(conn: Connection, definition: dict) -> set[str]:
    """Validate a rule and return the fields it uses."""
    try:
        _, _, fields = compile_rule(definition)
    except RuleError as exc:
        raise AppError(422, str(exc)) from exc
    for manager in managers_in(definition):
        _need_person(conn, manager, "manager in the rule", active=False)
    return fields


def set_rule(conn: Connection, actor: str, role_id: str, definition: dict | None) -> str:
    """Save a rule. High-risk roles need a second person to approve it.

    Pass None to remove the rule. Returns 'active', 'draft' or 'removed'.
    """
    role = _need(conn, role_id, actor, "manage")
    _lock_rules(conn, role_id)
    conn.execute(
        "UPDATE role_rule SET status = 'rejected', decided_by = %s, decided_at = now() "
        "WHERE role_id = %s AND status = 'draft'",
        (actor, role_id),
    )
    if definition is None:
        conn.execute(
            "UPDATE role_rule SET status = 'retired' WHERE role_id = %s AND status = 'active'",
            (role_id,),
        )
        audit(conn, actor, "rule.removed", role_id)
        enqueue(conn, role_id, "rule_changed")
        return "removed"

    fields = check_rule(conn, definition)
    status = "draft" if role["risk_tier"] == "high" else "active"
    if status == "active":
        conn.execute(
            "UPDATE role_rule SET status = 'retired' WHERE role_id = %s AND status = 'active'",
            (role_id,),
        )
        enqueue(conn, role_id, "rule_changed")
    version = conn.execute(
        "INSERT INTO role_rule (role_id, version, definition, fields, status, created_by) "
        "SELECT %s, coalesce(max(version), 0) + 1, %s, %s, %s, %s FROM role_rule "
        "WHERE role_id = %s RETURNING version",
        (role_id, Jsonb(definition), sorted(fields), status, actor, role_id),
    ).fetchone()["version"]
    audit(conn, actor, f"rule.{status}", role_id, version=version, definition=definition)
    return status


def decide_rule(conn: Connection, actor: str, role_id: str, version: int, approve: bool) -> None:
    _need(conn, role_id, actor, "manage")
    _lock_rules(conn, role_id)
    draft = conn.execute(
        "SELECT * FROM role_rule WHERE role_id = %s AND version = %s AND status = 'draft'",
        (role_id, version),
    ).fetchone()
    if draft is None:
        raise AppError(409, "This rule is no longer waiting for approval")
    if approve and draft["created_by"] == actor:
        raise AppError(403, "Someone other than the author must approve this rule")
    if approve:
        check_rule(conn, draft["definition"])
        conn.execute(
            "UPDATE role_rule SET status = 'retired' WHERE role_id = %s AND status = 'active'",
            (role_id,),
        )
        enqueue(conn, role_id, "rule_changed")
    conn.execute(
        "UPDATE role_rule SET status = %s, decided_by = %s, decided_at = now() "
        "WHERE role_id = %s AND version = %s",
        ("active" if approve else "rejected", actor, role_id, version),
    )
    audit(conn, actor, "rule.approved" if approve else "rule.rejected", role_id, version=version)


def _lock_rules(conn: Connection, role_id: str) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-rule'), hashtext(%s))", (role_id,))


# --- assignments -----------------------------------------------------------


def add_assignment(
    conn: Connection, actor: str, role_id: str, relation: str,
    identity_id: str | None = None, holder_role_id: str | None = None,
    valid_from: datetime | None = None, valid_until: datetime | None = None, reason: str = "",
) -> str:  # fmt: skip
    if relation not in RELATIONS:
        raise AppError(422, "Unknown relation")
    if (identity_id is None) == (holder_role_id is None):
        raise AppError(422, "Choose either one identity or one role")
    # Nesting hands control of members to another role's owners, so like
    # ownership it needs an owner here.
    simple = relation in ("member", "excluded") and holder_role_id is None
    role = _need(conn, role_id, actor, "edit_members" if simple else "manage")

    now = datetime.now(UTC)
    if valid_until and valid_until <= max(now, valid_from or now):
        raise AppError(422, "The end date must be in the future and after the start date")
    if role["risk_tier"] == "high" and relation == "member" and valid_until is None:
        raise AppError(422, "Members of a high-risk role need an end date")

    # Serialize changes to the role graph so two edits cannot form a loop together.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-graph'))")
    if identity_id is not None:
        found = conn.execute(
            "SELECT kind, status FROM identity WHERE id = %s FOR SHARE", (identity_id,)
        ).fetchone()
        if found is None:
            raise AppError(422, "Identity not found")
        if found["status"] != "active" and relation != "excluded":
            raise AppError(422, "This identity is inactive")
        if relation in ("owner", "maintainer") and found["kind"] != "person":
            raise AppError(422, "Owners and maintainers must be people, or roles made of people")
    else:
        other = conn.execute(
            "SELECT archived FROM role WHERE id = %s FOR SHARE", (holder_role_id,)
        ).fetchone()
        if other is None or other["archived"]:
            raise AppError(422, "Role not found, or archived")
        if relation in ("member", "excluded") and _depends_on(conn, holder_role_id, role_id):
            raise AppError(409, "That would create a loop: the other role already depends on this")

    duplicate = conn.execute(
        "SELECT 1 FROM role_assignment WHERE role_id = %s AND relation = %s "
        "AND holder_identity_id IS NOT DISTINCT FROM %s "
        "AND holder_role_id IS NOT DISTINCT FROM %s AND valid_until > now()",
        (role_id, relation, identity_id, holder_role_id),
    ).fetchone()
    if duplicate:
        raise AppError(409, f"Already listed as {relation}. End that entry first to change it")

    row = conn.execute(
        "INSERT INTO role_assignment (role_id, relation, holder_identity_id, holder_role_id, "
        "valid_from, valid_until, reason, granted_by) "
        "VALUES (%s, %s, %s, %s, coalesce(%s::timestamptz, now()), "
        "coalesce(%s::timestamptz, 'infinity'), %s, %s) "
        "RETURNING id::text",
        (role_id, relation, identity_id, holder_role_id, valid_from, valid_until, reason, actor),
    ).fetchone()
    audit(
        conn, actor, f"{relation}.added", role_id, assignment=row["id"],
        holder=identity_id or holder_role_id, holder_type="identity" if identity_id else "role",
        until=valid_until.isoformat() if valid_until else None, reason=reason,
    )  # fmt: skip
    if relation in ("member", "excluded"):
        enqueue(
            conn, role_id, f"{relation}_added", valid_from,
            URGENT if relation == "excluded" else 5,
        )  # fmt: skip
        if valid_until:
            enqueue(conn, role_id, f"{relation}_expired", valid_until, URGENT)
    return row["id"]


def add_members(
    conn: Connection, actor: str, role_id: str, holders: list[tuple[str, str]],
    valid_from: datetime | None = None, valid_until: datetime | None = None, reason: str = "",
) -> int:  # fmt: skip
    """Add several members with the same dates. Adds all of them or none."""
    # A fixed order stops two overlapping requests from blocking each other.
    for kind, holder in sorted(set(holders)):
        try:
            add_assignment(
                conn, actor, role_id, "member",
                holder if kind == "identity" else None, holder if kind == "role" else None,
                valid_from, valid_until, reason,
            )  # fmt: skip
        except AppError as exc:
            if len(holders) == 1 or exc.status in (403, 404):
                raise
            raise AppError(exc.status, f"{_name(conn, kind, holder)}: {exc.message}") from exc
    return len(set(holders))


def _name(conn: Connection, kind: str, holder: str) -> str:
    query = (
        "SELECT name FROM identity WHERE id = %s"
        if kind == "identity"
        else "SELECT name FROM role WHERE id = %s"
    )
    row = conn.execute(query, (holder,)).fetchone()
    return row["name"] if row else holder


def change_end(
    conn: Connection, actor: str, assignment_id: str, valid_until: datetime | None
) -> None:
    """Extend, shorten or remove the end date of a current or scheduled membership."""
    row = conn.execute(
        "SELECT id::text AS id, role_id, holder_identity_id, holder_role_id, valid_from, "
        "nullif(valid_until, 'infinity') AS valid_until FROM role_assignment "
        "WHERE id::text = %s AND relation = 'member' AND valid_until > now() FOR UPDATE",
        (assignment_id,),
    ).fetchone()
    if row is None:
        raise AppError(404, "This membership was not found, or has already ended")
    named = row["holder_role_id"] is None
    role = _need(conn, row["role_id"], actor, "edit_members" if named else "manage")
    if valid_until and valid_until <= max(datetime.now(UTC), row["valid_from"]):
        raise AppError(422, "The end date must be in the future and after the start date")
    if role["risk_tier"] == "high" and valid_until is None:
        raise AppError(422, "Members of a high-risk role need an end date")
    conn.execute(
        "UPDATE role_assignment SET valid_until = coalesce(%s::timestamptz, 'infinity') "
        "WHERE id::text = %s",
        (valid_until, assignment_id),
    )
    audit(
        conn, actor, "member.end_changed", row["role_id"], assignment=row["id"],
        holder=row["holder_identity_id"] or row["holder_role_id"],
        previous=row["valid_until"].isoformat() if row["valid_until"] else None,
        until=valid_until.isoformat() if valid_until else None,
    )  # fmt: skip
    enqueue(conn, row["role_id"], "end_date_changed")
    if valid_until:
        enqueue(conn, row["role_id"], "member_expired", valid_until, URGENT)


def end_assignment(conn: Connection, actor: str, assignment_id: str) -> None:
    row = conn.execute(
        "SELECT id::text AS id, role_id, relation, holder_identity_id, holder_role_id "
        "FROM role_assignment WHERE id::text = %s AND valid_until > now()",
        (assignment_id,),
    ).fetchone()
    if row is None:
        raise AppError(404, "This entry was not found, or has already ended")
    role_id, relation = row["role_id"], row["relation"]
    # Lifting an exclusion restores access, so a maintainer cannot do it.
    simple = relation == "member" and row["holder_role_id"] is None
    _need(conn, role_id, actor, "edit_members" if simple else "manage")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oam-graph'))")
    conn.execute(
        "UPDATE role_assignment SET valid_until = greatest(valid_from, now()), ended_by = %s "
        "WHERE id::text = %s",
        (actor, assignment_id),
    )
    if relation == "owner" and not person_owners(conn, role_id):
        raise AppError(409, "A role needs at least one active person as owner")
    audit(
        conn, actor, f"{relation}.ended", role_id, assignment=row["id"],
        holder=row["holder_identity_id"] or row["holder_role_id"],
    )  # fmt: skip
    if relation in ("member", "excluded"):
        enqueue(conn, role_id, f"{relation}_ended", priority=URGENT)


def person_owners(conn: Connection, role_id: str) -> list[str]:
    """Active people who own a role, directly or through another role."""
    rows = conn.execute(
        f"SELECT i.id FROM identity i WHERE i.kind = 'person' AND i.status = 'active' "  # noqa: S608
        f"AND EXISTS (SELECT 1 FROM role_assignment a WHERE a.role_id = %s "
        f"AND a.relation = 'owner' AND {VALID_NOW} AND (a.holder_identity_id = i.id "
        f"OR EXISTS (SELECT 1 FROM current_member m "
        f"WHERE m.role_id = a.holder_role_id AND m.identity_id = i.id)))",
        (role_id,),
    )
    return [r["id"] for r in rows]


def _depends_on(conn: Connection, start: str, target: str) -> bool:
    """Whether `start` is built, at any depth, from `target`."""
    return start == target or bool(
        conn.execute(
            "WITH RECURSIVE t(id) AS ("
            "  SELECT holder_role_id FROM role_assignment WHERE role_id = %(start)s "
            "  AND holder_role_id IS NOT NULL AND relation IN ('member', 'excluded') "
            "  AND valid_until > now()"
            "  UNION SELECT a.holder_role_id FROM role_assignment a JOIN t ON a.role_id = t.id "
            "  WHERE a.holder_role_id IS NOT NULL AND a.relation IN ('member', 'excluded') "
            "  AND a.valid_until > now()"
            ") SELECT 1 FROM t WHERE id = %(target)s",
            {"start": start, "target": target},
        ).fetchone()
    )


# --- held removals ---------------------------------------------------------


def release_hold(conn: Connection, actor: str, role_id: str, hold_hash: str) -> None:
    """Allow a held removal. Applies only to the exact members that were reviewed."""
    role = _need(conn, role_id, actor, "manage")
    if not role["hold_hash"] or role["hold_hash"] != hold_hash:
        raise AppError(409, "The held change is different now. Review it again")
    conn.execute(
        "UPDATE role SET approved_removal_hash = hold_hash WHERE id = %s AND hold_hash = %s",
        (role_id, hold_hash),
    )
    audit(conn, actor, "removal.approved", role_id, removals=role["hold_removals"])
    enqueue(conn, role_id, "hold_released", priority=URGENT)


def _need_person(conn: Connection, identity_id: str, label: str, active: bool = True) -> None:
    row = conn.execute("SELECT kind, status FROM identity WHERE id = %s", (identity_id,)).fetchone()
    if row is None or row["kind"] != "person" or (active and row["status"] != "active"):
        raise AppError(422, f"The {label} must be {'an active' if active else 'a known'} person")
