"""Settings, read from environment variables."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    auth_mode: str = ""
    secret_key: str = ""
    service_token: str = ""
    # A recalculation is held when it would remove more than guard_min members
    # AND more than guard_percent of the group.
    guard_min: int = 10
    guard_percent: int = 20

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        if not env.get("OAM_DATABASE_URL"):
            raise SystemExit("OAM_DATABASE_URL is not set")
        return cls(
            database_url=env["OAM_DATABASE_URL"],
            auth_mode=env.get("OAM_AUTH_MODE", ""),
            secret_key=env.get("OAM_SECRET_KEY", ""),
            service_token=env.get("OAM_SERVICE_TOKEN", ""),
            guard_min=int(env.get("OAM_GUARD_MIN", "10")),
            guard_percent=int(env.get("OAM_GUARD_PERCENT", "20")),
        )

    def check_api(self) -> None:
        """Refuse to serve without a deliberate choice of sign-in."""
        if self.auth_mode != "dev":
            raise SystemExit(
                "OAM_AUTH_MODE must be 'dev'. Dev mode has no passwords: anyone who can reach "
                "the app can sign in as anyone. OIDC sign-in is not built yet."
            )
        if len(self.secret_key) < 32:
            raise SystemExit("OAM_SECRET_KEY must be at least 32 characters")
        if self.service_token and len(self.service_token) < 32:
            raise SystemExit("OAM_SERVICE_TOKEN must be at least 32 characters")
