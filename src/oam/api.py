"""JSON API. The web screens use the same endpoints for every change."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from . import queries, roles, scim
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


class RoleIn(Body):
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
    role_id: Text | None = None
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    reason: LongText = ""


class HolderIn(Body):
    kind: Literal["identity", "role"]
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


@router.get("/roles", tags=["roles"])
def get_roles(conn: Conn, _: Person, q: Search = ""):
    return queries.list_roles(conn, q)


@router.post("/roles", status_code=201, tags=["roles"])
def post_role(body: RoleIn, conn: Conn, me: Person):
    roles.create_role(
        conn, me["id"], body.id, body.name, body.risk_tier, body.owner_id, body.description
    )
    return {"id": body.id}


def _role(conn: Conn, role_id: str) -> dict:
    role = queries.get_role(conn, role_id)
    if role is None:
        raise AppError(404, "Role not found")
    return role


@router.get("/roles/{role_id}", tags=["roles"])
def get_role(role_id: str, conn: Conn, me: Person):
    role = _role(conn, role_id)
    return role | {
        "rules": queries.get_rules(conn, role_id),
        "assignments": queries.list_assignments(conn, role_id),
        "members_hash": queries.members_hash(conn, role_id),
        "you_can": roles.powers(conn, role_id, me["id"]),
    }


@router.post("/roles/{role_id}/review", status_code=204, tags=["roles"])
def post_review(role_id: str, body: ReviewIn, conn: Conn, me: Person):
    """Confirm that the current members still need the role."""
    roles.review_members(conn, me["id"], role_id, body.members_hash)


@router.post("/roles/{role_id}/archive", status_code=204, tags=["roles"])
def post_archive(role_id: str, conn: Conn, me: Person):
    roles.archive_role(conn, me["id"], role_id)


@router.get("/roles/{role_id}/members", tags=["roles"])
def get_members(
    role_id: str, conn: Conn, _: Person, q: Search = "", after: Search = "", limit: Limit = 100
):
    _role(conn, role_id)
    return queries.list_members(conn, role_id, q, after, limit)


@router.put("/roles/{role_id}/rule", tags=["rules"])
def put_rule(role_id: str, body: RuleIn, conn: Conn, me: Person):
    return {"status": roles.set_rule(conn, me["id"], role_id, body.definition)}


@router.post("/roles/{role_id}/rule/preview", tags=["rules"])
def post_preview(role_id: str, body: RuleIn, conn: Conn, me: Person):
    _role(conn, role_id)
    if not roles.powers(conn, role_id, me["id"])["manage"]:
        raise AppError(403, "Only an owner of this role can preview a rule")
    if body.definition is not None:
        roles.check_rule(conn, body.definition)
    return preview(conn, role_id, body.definition)


@router.post("/roles/{role_id}/rule/{version}/decision", status_code=204, tags=["rules"])
def post_decision(role_id: str, version: int, body: DecisionIn, conn: Conn, me: Person):
    roles.decide_rule(conn, me["id"], role_id, version, body.approve)


@router.post("/roles/{role_id}/assignments", status_code=201, tags=["assignments"])
def post_assignment(role_id: str, body: AssignmentIn, conn: Conn, me: Person):
    key = roles.add_assignment(
        conn, me["id"], role_id, body.relation, body.identity_id, body.role_id,
        body.valid_from, body.valid_until, body.reason,
    )  # fmt: skip
    return {"id": key}


@router.post("/roles/{role_id}/members", status_code=201, tags=["assignments"])
def post_members(role_id: str, body: MembersIn, conn: Conn, me: Person):
    """Add up to 200 members with the same start, end and reason."""
    holders = [(h.kind, h.id) for h in body.holders]
    added = roles.add_members(
        conn, me["id"], role_id, holders, body.valid_from, body.valid_until, body.reason
    )
    return {"added": added}


@router.put("/assignments/{assignment_id}/end-date", status_code=204, tags=["assignments"])
def put_end_date(assignment_id: str, body: EndIn, conn: Conn, me: Person):
    roles.change_end(conn, me["id"], assignment_id, body.valid_until)


@router.post("/assignments/{assignment_id}/end", status_code=204, tags=["assignments"])
def post_end(assignment_id: str, conn: Conn, me: Person):
    roles.end_assignment(conn, me["id"], assignment_id)


@router.post("/roles/{role_id}/release-hold", status_code=204, tags=["roles"])
def post_release(role_id: str, body: ReleaseIn, conn: Conn, me: Person):
    roles.release_hold(conn, me["id"], role_id, body.hold_hash)


@router.get("/identities/{identity_id}/roles", tags=["identities"])
def get_identity_roles(identity_id: str, conn: Conn, _: Person):
    if queries.get_identity(conn, identity_id) is None:
        raise AppError(404, "Identity not found")
    return queries.identity_roles(conn, identity_id)


@router.get("/search", tags=["identities"])
def get_search(conn: Conn, me: Person, q: Search = "", grantable: bool = False):
    """Find people, accounts, agents and roles. With `grantable`, only roles you can add to."""
    if not q.strip():
        return []
    if grantable:
        actor = None if roles.is_admin(conn, me["id"]) else me["id"]
        found = queries.list_roles(conn, q, actor)[:20]
        return [
            {"id": r["id"], "name": r["name"], "kind": "role", "risk_tier": r["risk_tier"]}
            for r in found
        ]
    return queries.search_holders(conn, q)


@router.get("/attributes/{attribute}/values", tags=["rules"])
def get_values(attribute: str, conn: Conn, _: Person):
    """Values in use, to suggest while writing a rule."""
    if attribute not in ATTRIBUTES:
        raise AppError(404, "Unknown attribute")
    return queries.attribute_values(conn, attribute)
