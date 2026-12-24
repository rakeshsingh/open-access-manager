"""Sign-in and request checks.

Dev sign-in lets you pick any person, with no password. It exists so the app can
be tried before an identity provider is connected.
"""

import hashlib
import hmac
import time
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request
from psycopg import Connection

from .db import AppError

COOKIE = "oam_session"
SESSION_SECONDS = 8 * 3600


def get_conn(request: Request):
    """One transaction per request: committed on success, rolled back on error."""
    with request.app.state.pool.connection() as conn:
        yield conn


# scope="function": commit before the response is sent, so the caller never sees
# success for a change that then fails to save.
Conn = Annotated[Connection, Depends(get_conn, scope="function")]


def _sign(secret: str, text: str) -> str:
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def make_session(secret: str, identity_id: str) -> str:
    body = f"{int(time.time()) + SESSION_SECONDS}|{identity_id}"
    return f"{_sign(secret, body)}|{body}"


def read_session(secret: str, cookie: str) -> str | None:
    signature, _, body = cookie.partition("|")
    if not hmac.compare_digest(signature.encode(), _sign(secret, body).encode()):
        return None
    expires, _, identity_id = body.partition("|")
    return identity_id if int(expires) > time.time() else None


def check_same_origin(request: Request) -> None:
    """Refuse cross-site requests that try to use someone's session."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    # Browsers set Sec-Fetch-Site themselves and pages cannot change it. Prefer it:
    # forwarding services such as Codespaces rewrite Host, so comparing Origin
    # with Host would refuse genuine requests there.
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        allowed = site in ("same-origin", "none")
    else:
        origin = request.headers.get("origin")
        allowed = origin is None or urlsplit(origin).netloc == request.headers.get("host")
    if not allowed:
        raise AppError(403, "Cross-site request refused")


def optional_person(request: Request, conn: Conn) -> dict | None:
    cookie = request.cookies.get(COOKIE)
    settings = request.app.state.settings
    identity_id = read_session(settings.secret_key, cookie) if cookie else None
    if identity_id is None:
        return None
    check_same_origin(request)
    # Checked on every request, so a termination ends the session at once.
    return conn.execute(
        "SELECT id, name FROM identity WHERE id = %s AND status = 'active' AND kind = 'person'",
        (identity_id,),
    ).fetchone()


def signed_in(person: Annotated[dict | None, Depends(optional_person)]) -> dict:
    if person is None:
        raise AppError(401, "Sign in first")
    return person


def service(request: Request) -> str:
    expected = request.app.state.settings.service_token
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if (
        not expected
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(given.encode(), expected.encode())
    ):
        raise AppError(401, "A valid service token is required")
    return "service"


Person = Annotated[dict, Depends(signed_in)]
Service = Annotated[str, Depends(service)]
