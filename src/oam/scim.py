"""Exports data in SCIM form (RFC 7643), for loading into an identity data lake.

This is an export, not a SCIM server: there is no filtering, patching or
discovery. Members are exported separately as grants because large groups are
impractical to resend whole, and because SCIM has no place for why someone
belongs or until when.
"""

from psycopg import Connection

USER = "urn:ietf:params:scim:schemas:core:2.0:User"
ENTERPRISE = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
# Not standardized: this project's own schemas.
OAM_USER = "urn:oam:params:scim:schemas:extension:1.0:User"
OAM_WORKLOAD = "urn:oam:params:scim:schemas:1.0:Workload"
OAM_GROUP = "urn:oam:params:scim:schemas:extension:1.0:Group"
OAM_GRANT = "urn:oam:params:scim:schemas:1.0:Grant"


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def user(i: dict) -> dict:
    enterprise = _clean(
        {
            "department": i["department"],
            "manager": {"value": i["manager_id"]} if i["manager_id"] else None,
        }
    )
    extension = _clean(
        {"jobFamily": i["job_family"], "jobLevel": i["job_level"], "location": i["location"]}
    )
    return _clean(
        {
            "schemas": [USER]
            + ([ENTERPRISE] if enterprise else [])
            + ([OAM_USER] if extension else []),
            "id": i["id"],
            "externalId": i["id"],
            "userName": i["email"] or i["id"],
            "displayName": i["name"],
            "active": i["status"] == "active",
            "emails": [{"value": i["email"], "primary": True}] if i["email"] else None,
            ENTERPRISE: enterprise or None,
            OAM_USER: extension or None,
            "meta": {"resourceType": "User", "lastModified": i["updated_at"]},
        }
    )


def workload(i: dict) -> dict:
    return {
        "schemas": [OAM_WORKLOAD],
        "id": i["id"],
        "externalId": i["id"],
        "displayName": i["name"],
        "active": i["status"] == "active",
        "kind": i["kind"],
        "sponsor": {"value": i["sponsor_id"]},
        "meta": {"resourceType": "Workload", "lastModified": i["updated_at"]},
    }


def group(r: dict) -> dict:
    return {
        "schemas": [GROUP, OAM_GROUP],
        "id": r["id"],
        "externalId": r["id"],
        "displayName": r["name"],
        OAM_GROUP: {
            "description": r["description"],
            "riskTier": r["risk_tier"],
            "active": not r["archived"],
        },
        "meta": {"resourceType": "Group", "created": r["created_at"]},
    }


def grant(g: dict) -> dict:
    return _clean(
        {
            "schemas": [OAM_GRANT],
            "id": g["key"],
            "group": {"value": g["group_id"]},
            "member": {"value": g["identity_id"], "kind": g["kind"]},
            "source": {"type": g["source_type"], "value": g["source_id"]},
            "validUntil": g["until"],
        }
    )


_QUERIES = {
    "users": (
        "SELECT *, id AS key FROM identity WHERE kind = 'person' AND id > %s ORDER BY id LIMIT %s",
        user,
    ),
    "workloads": (
        "SELECT *, id AS key FROM identity WHERE kind <> 'person' AND id > %s ORDER BY id LIMIT %s",
        workload,
    ),
    "groups": ("SELECT *, id AS key FROM access_group WHERE id > %s ORDER BY id LIMIT %s", group),
    "grants": (
        "SELECT * FROM (SELECT e.group_id, e.identity_id, e.source_type, e.source_id, i.kind, "
        "nullif(e.valid_until, 'infinity') AS until, "
        "concat_ws('/', e.group_id, e.identity_id, e.source_type, e.source_id) AS key "
        "FROM effective_member e JOIN identity i ON i.id = e.identity_id AND i.status = 'active' "
        "JOIN access_group r ON r.id = e.group_id AND NOT r.archived "
        "WHERE e.valid_until > now()) g "
        "WHERE key > %s ORDER BY key LIMIT %s",
        grant,
    ),
}
RESOURCES = tuple(_QUERIES)


def export(conn: Connection, resource: str, after: str, limit: int) -> dict:
    query, convert = _QUERIES[resource]
    rows = conn.execute(query, (after, limit)).fetchall()
    return {
        "Resources": [convert(r) for r in rows],
        "cursor": rows[-1]["key"] if rows else after,
        "more": len(rows) == limit,
    }
