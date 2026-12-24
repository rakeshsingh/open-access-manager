"""The web application: pages, sign-in and error handling."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from importlib import resources
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from . import __version__, api, auth, queries, roles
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
            return f"Everyone below {who}"
        return f"Direct reports of {who}"
    for key, word in (("all", " and "), ("any", " or ")):
        if key in rule:
            text = word.join(describe(c, names, False) for c in rule[key])
            return text if top or len(rule[key]) == 1 else f"({text})"
    value = rule["value"]
    value = ", ".join(map(str, value)) if isinstance(value, list) else value
    return f"{LABELS[rule['attr']]} {OP_LABELS[rule['op']]} {value}"


templates.env.globals.update(describe=describe, ATTRIBUTES=ATTRIBUTES, LABELS=LABELS)


def show_time(t: datetime | None, last_day: bool = False) -> Markup | str:
    """A time the browser rewrites in the reader's own time zone.

    Access that ends at midnight is shown by its last full day.
    """
    if t is None:
        return ""
    shown = t - timedelta(seconds=1) if last_day else t
    text = f"{shown.day} {shown:%b %Y}" + ("" if last_day else f", {shown:%H:%M} UTC")
    kind = "day" if last_day else "stamp"
    return Markup('<time datetime="{}" data-show="{}">{}</time>').format(
        shown.isoformat(), kind, text
    )


templates.env.filters["day"] = lambda t: show_time(t, last_day=True)
templates.env.filters["stamp"] = show_time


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
            "admin": roles.is_admin(conn, me["id"]),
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
            "  AND m.role_id = %(admin)s) AS admin "
            "FROM identity i WHERE i.kind = 'person' AND i.status = 'active' "
            "AND strpos(lower(i.name || ' ' || i.id), lower(%(q)s)) > 0 "
            "ORDER BY admin DESC, i.name LIMIT 30",
            {"q": q.strip(), "admin": roles.ADMIN_ROLE},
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
    def home(
        request: Request, conn: auth.Conn, me: auth.Person, q: api.Search = "", mine: bool = False
    ):
        found = queries.list_roles(conn, q, me["id"] if mine else None)
        return render(request, conn, me, "roles.html", roles=found, q=q, mine=mine)

    @app.get("/roles/new", include_in_schema=False)
    def new_role(request: Request, conn: auth.Conn, me: auth.Person):
        return render(request, conn, me, "role_new.html")

    @app.get("/roles/{role_id}", include_in_schema=False)
    def role_page(
        request: Request, role_id: str, conn: auth.Conn, me: auth.Person,
        q: api.Search = "", after: api.Search = "",
    ):  # fmt: skip
        role = queries.get_role(conn, role_id)
        if role is None:
            raise AppError(404, "Role not found")
        assignments = queries.list_assignments(conn, role_id)
        by_relation = {r: [a for a in assignments if a["relation"] == r] for r in roles.RELATIONS}
        rules = queries.get_rules(conn, role_id)
        managers = set().union(*(roles.managers_in(r["definition"]) for r in rules.values()), set())
        names = {
            r["id"]: r["name"]
            for r in conn.execute(
                "SELECT id, name FROM identity WHERE id = ANY(%s)", (list(managers),)
            )
        }
        return render(
            request, conn, me, "role.html",
            role=role, rules=rules, names=names, by=by_relation, q=q, after=after,
            members=queries.list_members(conn, role_id, q, after, 50),
            can=roles.powers(conn, role_id, me["id"]),
            audit=queries.recent_audit(conn, role_id),
        )  # fmt: skip

    @app.get("/identities/{identity_id}", include_in_schema=False)
    def identity_page(request: Request, identity_id: str, conn: auth.Conn, me: auth.Person):
        identity = queries.get_identity(conn, identity_id)
        if identity is None:
            raise AppError(404, "Identity not found")
        return render(
            request, conn, me, "identity.html",
            identity=identity, roles=queries.identity_roles(conn, identity_id),
            sponsored=queries.sponsored(conn, identity_id),
        )  # fmt: skip

    @app.get("/attention", include_in_schema=False)
    def attention_page(request: Request, conn: auth.Conn, me: auth.Person):
        return render(request, conn, me, "attention.html")
