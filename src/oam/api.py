"""JSON API. The web screens use the same endpoints for every change."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from . import groups, queries, scim
from .auth import Conn, Person, Service
from .db import AppError
from .identities import import_identities
from .membership import preview
from .rules import ATTRIBUTES

router = APIRouter(prefix="/api/v1")

Text = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00]*$"),
]
LongText = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^[^\x00]*$")
]
Search = Annotated[str, Query(max_length=200, pattern=r"^[^\x00]*$")]
Limit = Annotated[int, Query(ge=1, le=5000)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IdentityIn(Body):
    id: Text
    kind: Literal["person", "system", "agent"]
    name: Text
    email: Text | None = None
    status: Literal["active", "inactive"] = "active"
    manager_id: Text | None = None
    sponsor_id: Text | None = None
    department: Text | None = None
    job_family: Text | None = None
    job_level: Annotated[int, Field(ge=0, le=1000)] | None = None
    location: Text | None = None


class ImportIn(Body):
    identities: Annotated[list[IdentityIn], Field(min_length=1, max_length=20000)]
    allow_mass_deactivation: bool = False


class GroupIn(Body):
    id: Text
    name: Text
    description: LongText = ""
    risk_tier: Literal["low", "medium", "high"]
    owner_id: Text


class RuleIn(Body):
    definition: dict[str, Any] | None


class AssignmentIn(Body):
    relation: Literal["owner", "maintainer", "member", "excluded"]
    identity_id: Text | None = None
    group_id: Text | None = None
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    reason: LongText = ""


class HolderIn(Body):
    kind: Literal["identity", "group"]
    id: Text


class MembersIn(Body):
    holders: Annotated[list[HolderIn], Field(min_length=1, max_length=200)]
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    reason: LongText = ""


class EndIn(Body):
    valid_until: AwareDatetime | None


class ReviewIn(Body):
    members_hash: Text


class DecisionIn(Body):
    approve: bool


class ReleaseIn(Body):
    hold_hash: Text


# --- for other systems (service token) ------------------------------------


@router.post("/identities/import", tags=["integration"])
def post_import(body: ImportIn, conn: Conn, caller: Service):
    rows = [i.model_dump() for i in body.identities]
    return import_identities(conn, rows, caller, body.allow_mass_deactivation)


@router.get("/changes", tags=["integration"])
def get_changes(
    conn: Conn,
    _: Service,
    after: Annotated[str, Query(pattern=r"^(\d{1,18}-\d{1,18})?$")] = "",
    limit: Limit = 500,
):
    return queries.changes(conn, after, limit)


@router.get("/export/{resource}", tags=["integration"])
def get_export(
    resource: Literal["users", "workloads", "groups", "grants"],
    conn: Conn,
    _: Service,
    after: Search = "",
    limit: Limit = 1000,
):
    return scim.export(conn, resource, after, limit)


# --- for people ------------------------------------------------------------


@router.get("/groups", tags=["groups"])
def get_groups(conn: Conn, _: Person, q: Search = ""):
    return queries.list_groups(conn, q)


@router.post("/groups", status_code=201, tags=["groups"])
def post_group(body: GroupIn, conn: Conn, me: Person):
    groups.create_group(
        conn, me["id"], body.id, body.name, body.risk_tier, body.owner_id, body.description
    )
    return {"id": body.id}


def _group(conn: Conn, group_id: str) -> dict:
    group = queries.get_group(conn, group_id)
    if group is None:
        raise AppError(404, "Group not found")
    return group


@router.get("/groups/{group_id}", tags=["groups"])
def get_group(group_id: str, conn: Conn, me: Person):
    group = _group(conn, group_id)
    return group | {
        "rules": queries.get_rules(conn, group_id),
        "assignments": queries.list_assignments(conn, group_id),
        "members_hash": queries.members_hash(conn, group_id),
        "you_can": groups.powers(conn, group_id, me["id"]),
    }


@router.post("/groups/{group_id}/review", status_code=204, tags=["groups"])
def post_review(group_id: str, body: ReviewIn, conn: Conn, me: Person):
    """Confirm that the current members still need the group."""
    groups.review_members(conn, me["id"], group_id, body.members_hash)


@router.post("/groups/{group_id}/archive", status_code=204, tags=["groups"])
def post_archive(group_id: str, conn: Conn, me: Person):
    groups.archive_group(conn, me["id"], group_id)


@router.get("/groups/{group_id}/members", tags=["groups"])
def get_members(
    group_id: str, conn: Conn, _: Person, q: Search = "", after: Search = "", limit: Limit = 100
):
    _group(conn, group_id)
    return queries.list_members(conn, group_id, q, after, limit)


@router.put("/groups/{group_id}/rule", tags=["rules"])
def put_rule(group_id: str, body: RuleIn, conn: Conn, me: Person):
    return {"status": groups.set_rule(conn, me["id"], group_id, body.definition)}


@router.post("/groups/{group_id}/rule/preview", tags=["rules"])
def post_preview(group_id: str, body: RuleIn, conn: Conn, me: Person):
    _group(conn, group_id)
    if not groups.powers(conn, group_id, me["id"])["manage"]:
        raise AppError(403, "Only an owner of this group can preview a rule")
    if body.definition is not None:
        groups.check_rule(conn, body.definition)
    return preview(conn, group_id, body.definition)


@router.post("/groups/{group_id}/rule/{version}/decision", status_code=204, tags=["rules"])
def post_decision(group_id: str, version: int, body: DecisionIn, conn: Conn, me: Person):
    groups.decide_rule(conn, me["id"], group_id, version, body.approve)


@router.post("/groups/{group_id}/assignments", status_code=201, tags=["assignments"])
def post_assignment(group_id: str, body: AssignmentIn, conn: Conn, me: Person):
    key = groups.add_assignment(
        conn, me["id"], group_id, body.relation, body.identity_id, body.group_id,
        body.valid_from, body.valid_until, body.reason,
    )  # fmt: skip
    return {"id": key}


@router.post("/groups/{group_id}/members", status_code=201, tags=["assignments"])
def post_members(group_id: str, body: MembersIn, conn: Conn, me: Person):
    """Add up to 200 members with the same start, end and reason."""
    holders = [(h.kind, h.id) for h in body.holders]
    added = groups.add_members(
        conn, me["id"], group_id, holders, body.valid_from, body.valid_until, body.reason
    )
    return {"added": added}


@router.put("/assignments/{assignment_id}/end-date", status_code=204, tags=["assignments"])
def put_end_date(assignment_id: str, body: EndIn, conn: Conn, me: Person):
    groups.change_end(conn, me["id"], assignment_id, body.valid_until)


@router.post("/assignments/{assignment_id}/end", status_code=204, tags=["assignments"])
def post_end(assignment_id: str, conn: Conn, me: Person):
    groups.end_assignment(conn, me["id"], assignment_id)


@router.post("/groups/{group_id}/release-hold", status_code=204, tags=["groups"])
def post_release(group_id: str, body: ReleaseIn, conn: Conn, me: Person):
    groups.release_hold(conn, me["id"], group_id, body.hold_hash)


@router.get("/identities/{identity_id}/groups", tags=["identities"])
def get_identity_groups(identity_id: str, conn: Conn, _: Person):
    if queries.get_identity(conn, identity_id) is None:
        raise AppError(404, "Identity not found")
    return queries.identity_groups(conn, identity_id)


@router.get("/search", tags=["identities"])
def get_search(conn: Conn, me: Person, q: Search = "", grantable: bool = False):
    """Find people, accounts, agents and groups. With `grantable`, only groups you can add to."""
    if not q.strip():
        return []
    if grantable:
        actor = None if groups.is_admin(conn, me["id"]) else me["id"]
        found = queries.list_groups(conn, q, actor)[:20]
        return [
            {"id": r["id"], "name": r["name"], "kind": "group", "risk_tier": r["risk_tier"]}
            for r in found
        ]
    return queries.search_holders(conn, q)


@router.get("/attributes/{attribute}/values", tags=["rules"])
def get_values(attribute: str, conn: Conn, _: Person):
    """Values in use, to suggest while writing a rule."""
    if attribute not in ATTRIBUTES:
        raise AppError(404, "Unknown attribute")
    return queries.attribute_values(conn, attribute)
