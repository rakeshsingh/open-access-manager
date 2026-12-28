"""The web application: pages, sign-in and error handling."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Annotated, Literal

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from . import __version__, api, auth, groups, queries
from .config import Settings
from .db import AppError, make_pool
from .rules import ATTRIBUTES

HERE = resources.files("oam")
templates = Jinja2Templates(directory=str(HERE / "templates"))

LABELS = {
    "department": "Department",
    "job_family": "Job family",
    "job_level": "Job level",
    "location": "Location",
}
OP_LABELS = {
    "eq": "is",
    "neq": "is not",
    "gte": "is at least",
    "lte": "is at most",
    "in": "is one of",
}


def describe(rule: dict, names: dict[str, str] | None = None, top: bool = True) -> str:
    """A rule in plain words."""
    names = names or {}
    if "reports_to" in rule:
        who = names.get(rule["reports_to"], rule["reports_to"])
        if rule.get("depth", "direct") == "all":
            return f"{'Everyone' if top else 'everyone'} below {who}"
        return f"{'Direct' if top else 'direct'} reports of {who}"
    for key, word in (("all", " and "), ("any", " or ")):
        if key in rule:
            parts = [describe(c, names, False) for c in rule[key]]
            if top:
                parts[0] = describe(rule[key][0], names)
            text = word.join(parts)
            return text if top or len(rule[key]) == 1 else f"({text})"
    value = rule["value"]
    value = ", ".join(map(str, value)) if isinstance(value, list) else value
    label = LABELS[rule["attr"]]
    return f"{label if top else label.lower()} {OP_LABELS[rule['op']]} {value}"


templates.env.globals.update(describe=describe, ATTRIBUTES=ATTRIBUTES, LABELS=LABELS)


def show_time(t: datetime | None, kind: str = "stamp") -> Markup | str:
    """A time the browser rewrites in the reader's own time zone.

    Access that ends at midnight is shown by its last full day.
    """
    if t is None:
        return ""
    shown = t - timedelta(seconds=1) if kind == "end" else t
    text = f"{shown.day} {shown:%b %Y, %H:%M} UTC"
    return Markup('<time datetime="{}" data-show="{}">{}</time>').format(t.isoformat(), kind, text)


def time_left(end: datetime) -> str:
    seconds = (end - datetime.now(UTC)).total_seconds()
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {unit}{'' if n == 1 else 's'} left"
    return "Ending now"


def time_share(start: datetime | None, end: datetime) -> int:
    """Percentage of a time-limited membership still to run."""
    now = datetime.now(UTC)
    total = (end - (start or now)).total_seconds()
    return max(0, min(100, round(100 * (end - now).total_seconds() / total))) if total > 0 else 0


def history_line(e: dict) -> str:
    """An audit entry as a sentence. The caller adds who did it, and when."""
    d, who = e["detail"], e["holder_name"]
    n = lambda count: "1 member" if count == 1 else f"{count:,} members"  # noqa: E731
    lines = {
        "group.created": "Created this group",
        "group.archived": "Archived this group",
        "rule.active": "Saved a new rule",
        "rule.draft": "Proposed a new rule",
        "rule.approved": "Approved the proposed rule",
        "rule.rejected": "Turned down the proposed rule",
        "rule.removed": "Removed the rule",
        "member.added": f"Added {who} as a member",
        "member.ended": f"Removed {who}",
        "member.end_changed": f"Changed when {who}'s membership ends",
        "owner.added": f"Made {who} an owner",
        "owner.ended": f"Removed {who} as an owner",
        "maintainer.added": f"Made {who} a maintainer",
        "maintainer.ended": f"Removed {who} as a maintainer",
        "excluded.added": f"Excluded {who}",
        "excluded.ended": f"Lifted the exclusion for {who}",
        "removal.held": f"Paused removing {n(d.get('removals', 0))} until someone reviews it",
        "removal.approved": f"Approved removing {n(d.get('removals') or 0)}",
        "members.reviewed": f"Reviewed {n(d.get('members') or 0)}",
        "members.changed": f"Updated members: {d.get('added')} added, {d.get('removed')} removed",
    }
    # Groups were called roles at first, and old audit entries can't be changed.
    action = re.sub(r"^role\.", "group.", e["action"])
    return lines.get(action, action)


templates.env.filters["ends"] = lambda t: show_time(t, "end")
templates.env.filters["day"] = lambda t: show_time(t, "day")
templates.env.filters["starts"] = lambda t: show_time(t, "start")
templates.env.filters["stamp"] = show_time
templates.env.filters["parse_time"] = lambda t: datetime.fromisoformat(t) if t else None
templates.env.globals.update(left=time_left, share=time_share, history_line=history_line)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check_api()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.pool = make_pool(settings.database_url)
        yield
        app.state.pool.close()

    app = FastAPI(title="Open Access Manager", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.include_router(api.router)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path not in ("/docs", "/redoc"):  # these load scripts from a CDN
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    def app_error(request: Request, exc: AppError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": exc.message}, exc.status)
        if exc.status == 401:
            return RedirectResponse("/sign-in", 303)
        return templates.TemplateResponse(
            request, "error.html", {"message": exc.message, "me": None}, exc.status
        )

    @app.exception_handler(RequestValidationError)
    def invalid(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"][1:])
        return JSONResponse({"error": f"{where}: {first['msg']}" if where else first["msg"]}, 422)

    pages(app)
    return app


def pages(app: FastAPI) -> None:
    def render(request: Request, conn, me: dict, name: str, **data) -> HTMLResponse:
        attention = queries.attention(conn)
        shared = {
            "me": me,
            "admin": groups.is_admin(conn, me["id"]),
            "attention": attention,
            "attention_count": sum(len(v) for v in attention.values()),
            "worker": queries.worker_status(conn),
        }
        return templates.TemplateResponse(request, name, shared | data)

    @app.get("/healthz", include_in_schema=False)
    def healthz(conn: auth.Conn):
        conn.execute("SELECT 1")
        return {"ok": True}

    @app.get("/sign-in", include_in_schema=False)
    def sign_in(request: Request, conn: auth.Conn, q: api.Search = ""):
        people = conn.execute(
            "SELECT i.id, i.name, i.department, "
            "EXISTS (SELECT 1 FROM current_member m WHERE m.identity_id = i.id "
            "  AND m.group_id = %(admin)s) AS admin "
            "FROM identity i WHERE i.kind = 'person' AND i.status = 'active' "
            "AND strpos(lower(i.name || ' ' || i.id), lower(%(q)s)) > 0 "
            "ORDER BY admin DESC, i.name LIMIT 30",
            {"q": q.strip(), "admin": groups.ADMIN_GROUP},
        ).fetchall()
        return templates.TemplateResponse(
            request, "sign_in.html", {"people": people, "q": q, "me": None}
        )

    @app.post("/sign-in", include_in_schema=False)
    def do_sign_in(request: Request, conn: auth.Conn, identity_id: Annotated[str, Form()]):
        auth.check_same_origin(request)
        person = conn.execute(
            "SELECT id FROM identity WHERE id = %s AND kind = 'person' AND status = 'active'",
            (identity_id,),
        ).fetchone()
        if person is None:
            raise AppError(422, "That person cannot sign in")
        response = RedirectResponse("/", 303)
        response.set_cookie(
            auth.COOKIE,
            auth.make_session(request.app.state.settings.secret_key, person["id"]),
            max_age=auth.SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/sign-out", include_in_schema=False)
    def sign_out(request: Request):
        auth.check_same_origin(request)
        response = RedirectResponse("/sign-in", 303)
        response.delete_cookie(auth.COOKIE)
        return response

    @app.get("/", include_in_schema=False)
    def home(request: Request, conn: auth.Conn, me: auth.Person):
        everything = None if groups.is_admin(conn, me["id"]) else me["id"]
        yours = queries.your_groups(conn, me["id"])
        return render(
            request, conn, me, "home.html",
            page="home", ending=queries.ending_soon(conn, everything),
            access=queries.identity_groups(conn, me["id"]),
            yours=yours, managed=[r for r in yours if r["owner"] or r["maintainer"]],
        )  # fmt: skip

    @app.get("/groups", include_in_schema=False)
    def group_list(
        request: Request, conn: auth.Conn, me: auth.Person, q: api.Search = "", mine: bool = False
    ):
        found = queries.your_groups(conn, me["id"], q) if mine else queries.list_groups(conn, q)
        page = "mine" if mine else "groups"
        return render(request, conn, me, "groups.html", page=page, groups=found, q=q, mine=mine)

    @app.get("/groups/new", include_in_schema=False)
    def new_group(request: Request, conn: auth.Conn, me: auth.Person):
        return render(request, conn, me, "group_new.html", page="groups")

    @app.get("/groups/{group_id}", include_in_schema=False)
    def group_page(
        request: Request, group_id: str, conn: auth.Conn, me: auth.Person,
        tab: Literal["members", "rule", "owners", "exclusions", "history", "settings"] = "members",
        show: Literal["all", "limited", "named", "rule", "nested"] = "all",
        q: api.Search = "", after: api.Search = "",
    ):  # fmt: skip
        group = queries.get_group(conn, group_id)
        if group is None:
            raise AppError(404, "Group not found")
        assignments = queries.list_assignments(conn, group_id)
        by_relation = {r: [a for a in assignments if a["relation"] == r] for r in groups.RELATIONS}
        rules = queries.get_rules(conn, group_id)
        managers = set().union(
            *(groups.managers_in(r["definition"]) for r in rules.values()), set()
        )
        names = {
            r["id"]: r["name"]
            for r in conn.execute(
                "SELECT id, name FROM identity WHERE id = ANY(%s)", (list(managers),)
            )
        }
        members = queries.list_members(conn, group_id, q, after, 50, show)
        return render(
            request, conn, me, "group.html",
            page="groups", tab=tab, show=show, q=q, after=after,
            group=group, rules=rules, names=names, by=by_relation,
            members=members if tab == "members" else [],
            counts=queries.member_counts(conn, group_id),
            members_hash=queries.members_hash(conn, group_id),
            can=groups.powers(conn, group_id, me["id"]),
            audit=queries.recent_audit(conn, group_id) if tab == "history" else [],
        )  # fmt: skip

    @app.get("/people", include_in_schema=False)
    def people(
        request: Request, conn: auth.Conn, me: auth.Person, q: api.Search = "",
        kind: Literal["all", "person", "system", "agent"] = "all", after: api.Search = "",
    ):  # fmt: skip
        found = queries.list_identities(conn, q, kind, after, 50)
        return render(request, conn, me, "people.html", page="people", found=found, q=q, kind=kind)

    @app.get("/identities/{identity_id}", include_in_schema=False)
    def identity_page(request: Request, identity_id: str, conn: auth.Conn, me: auth.Person):
        identity = queries.get_identity(conn, identity_id)
        if identity is None:
            raise AppError(404, "Identity not found")
        can_grant = groups.is_admin(conn, me["id"]) or queries.list_groups(conn, "", me["id"])
        return render(
            request, conn, me, "identity.html",
            page="people", identity=identity, groups=queries.identity_groups(conn, identity_id),
            sponsored=queries.sponsored(conn, identity_id), can_grant=bool(can_grant),
        )  # fmt: skip

    @app.get("/attention", include_in_schema=False)
    def attention_page(request: Request, conn: auth.Conn, me: auth.Person):
        return render(request, conn, me, "attention.html", page="attention")
