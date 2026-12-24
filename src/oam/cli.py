"""Command line: oam migrate | import FILE | bootstrap --admin ID | serve | worker"""

import argparse
import json
import logging
from pathlib import Path

from pydantic import ValidationError

from .config import Settings
from .db import AppError, make_pool, migrate
from .roles import ADMIN_ROLE, _need_person, insert_role
from .worker import run_forever


def main() -> None:
    parser = argparse.ArgumentParser(prog="oam", description="Open Access Manager")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database")
    load = commands.add_parser("import", help="import identities from a JSON file")
    load.add_argument("file", type=Path)
    boot = commands.add_parser("bootstrap", help="create the first platform admin")
    boot.add_argument("--admin", required=True, metavar="ID", help="an imported person's ID")
    serve = commands.add_parser("serve", help="run the API and web screens")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("worker", help="run the background worker")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = Settings.from_env()

    if args.command == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return

    pool = make_pool(settings.database_url, max_size=2)
    try:
        if args.command == "worker":
            run_forever(pool, settings)
            return
        with pool.connection() as conn:
            if args.command == "migrate":
                print("applied:", ", ".join(migrate(conn)) or "nothing new")
            elif args.command == "import":
                from .api import ImportIn
                from .identities import import_identities

                body = ImportIn.model_validate(json.loads(args.file.read_text()))
                rows = [i.model_dump() for i in body.identities]
                print(import_identities(conn, rows, "cli", body.allow_mass_deactivation))
            elif args.command == "bootstrap":
                print(bootstrap(conn, args.admin))
    except (AppError, ValidationError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        pool.close()


def bootstrap(conn, admin: str) -> str:
    """Create the admin role with its first member. Does nothing the second time."""
    if conn.execute("SELECT 1 FROM role WHERE id = %s", (ADMIN_ROLE,)).fetchone():
        return "already set up"
    _need_person(conn, admin, "admin")
    insert_role(
        conn, "cli", ADMIN_ROLE, "Platform admins", "high", admin,
        "Can create roles and manage every role.",
    )  # fmt: skip
    # The first admin has no end date, or everyone could be locked out later.
    conn.execute(
        "INSERT INTO role_assignment (role_id, relation, holder_identity_id, granted_by, reason) "
        "VALUES (%s, 'member', %s, 'cli', 'First platform admin')",
        (ADMIN_ROLE, admin),
    )
    return f"{admin} is now a platform admin"
