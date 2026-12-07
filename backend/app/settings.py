"""Runtime settings, from the environment. A secret is only ever a path (`*_FILE`); see app/secret_files.py."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import make_url

from .signin import SignInConfig, load_signin
from .db_auth import auth_mode, check_entra_url
from .secret_files import SecretConfigError, app_env, check_azure_env, read_secret

REPO = Path(__file__).resolve().parents[2]
MIN_AUDIT_RETENTION_MONTHS = 6


def _db_url(env: dict[str, str] | os._Environ) -> str:
    """GOAL_COACH_DB_URL_FILE (preferred; the URL can carry a password) or GOAL_COACH_DB_URL. The SQLite file
    default exists only locally: outside local the database location is configuration, never a baked-in file."""
    if auth_mode(env) == "entra":
        # No secret in an Entra URL (db_auth.check_entra_url refuses one that has a password), so it may be a plain setting or a
        # ConfigMap file in every environment. Both set is still refused: which one is meant?
        direct, path = (env.get("GOAL_COACH_DB_URL") or "").strip(), (env.get("GOAL_COACH_DB_URL_FILE") or "").strip()
        if direct and path:
            raise SecretConfigError("Set GOAL_COACH_DB_URL or GOAL_COACH_DB_URL_FILE, not both.")
        # The relaxation (a URL that needs no file) holds ONLY if the URL passes the Entra check: no user, password, odbc_connect or
        # other option that could carry a credential. A URL that fails is refused here, not accepted as a plain setting.
        if path:
            try:
                value = Path(path).read_text(encoding="utf-8").strip()
            except OSError:
                raise SecretConfigError("GOAL_COACH_DB_URL_FILE can't be read.") from None
            check_entra_url(make_url(value))
            return value
        if direct:
            check_entra_url(make_url(direct))
            return direct
    url = read_secret(env, "GOAL_COACH_DB_URL")
    if url:
        return url
    if app_env(env) != "local":
        raise SecretConfigError("GOAL_COACH_DB_URL_FILE (or GOAL_COACH_DB_URL) is required outside local: there is no default database.")
    var = REPO / "var"
    var.mkdir(exist_ok=True)
    # Deliberately not under data/: that folder holds the old app's files, which this app never touches.
    return f"sqlite:///{var / 'goal-coach.db'}"


def _dist_dir(value: str | None) -> Path | None:
    if value is None:
        return REPO / "dist"
    return Path(value) if value.strip() else None


@dataclass(frozen=True)
class Settings:
    # local (default) | demo | nonprod | production. Not local: no default database, HSTS on, and /api/docs and
    # /api/openapi.json off unless demo. The container image sets production, so forgetting it fails safe.
    app_env: str = field(default_factory=lambda: app_env(os.environ))
    db_url: str = field(default_factory=lambda: _db_url(os.environ))
    # Built React bundle, served from this process when present (one origin, LLD-03/04).
    # An empty GOAL_COACH_DIST turns static serving off (never resolves to the repo root).
    dist_dir: Path | None = field(default_factory=lambda: _dist_dir(os.environ.get("GOAL_COACH_DIST")))
    # The scripted coach pauses before replying so the demo feels conversational. Tests turn it off.
    scripted_delay: bool = field(default_factory=lambda: os.environ.get("GOAL_COACH_SCRIPTED_DELAY", "1") != "0")
    # scripted (default): the deterministic coach, no model calls. live: Claude on Microsoft Foundry
    # (app/coach/live/), which needs the ANTHROPIC_FOUNDRY_* settings and falls back to scripted turns.
    coach_mode: str = field(default_factory=lambda: (os.environ.get("GOAL_COACH_MODE") or "scripted").strip().lower())

    # none (default): no telemetry, OpenTelemetry isn't initialised. console: metadata-only spans to
    # stdout, through the G-12 allow-list (app/telemetry/). otlp: the same spans to Langfuse over
    # HTTP/protobuf (keys from LANGFUSE_* env or *_FILE paths, read in app/telemetry/otlp.py).
    telemetry_exporter: str = field(default_factory=lambda: (os.environ.get("TELEMETRY_EXPORTER") or "none").strip().lower())
    telemetry_environment: str = field(default_factory=lambda: (os.environ.get("TELEMETRY_ENVIRONMENT") or "local").strip().lower())

    # How long the audit log (app/telemetry/audit.py) must be kept: Alaska Data Privacy's decision, with
    # a 6-month minimum. A setting only: no job deletes audit rows, and nothing here enforces retention.
    audit_retention_months: int = field(default_factory=lambda: int(os.environ.get("AUDIT_RETENTION_MONTHS") or MIN_AUDIT_RETENTION_MONTHS))

    # POST /api/demo/reset wipes every demo person's drafts and coach sessions and needs only the demo
    # header. It fails closed: off (404) unless DEMO_RESET_ENABLED is exactly 1, whatever
    # TELEMETRY_ENVIRONMENT says; anything else, an invalid value included, means off. .env.example and the
    # test conftest set it for local use and tests. It never touches the audit log.
    demo_reset_enabled: bool = field(default_factory=lambda: os.environ.get("DEMO_RESET_ENABLED", "").strip() == "1")

    # -- Database engines and shared state (PR: shared state). Additive block. --
    # The database URL picks the engine: sqlite:/// for local work (the default), mssql+pyodbc:// for Azure SQL (Alaska selected it,
    # D37 closed). A URL with a password is a secret, so on a server it comes from a mounted file (GOAL_COACH_DB_URL_FILE,
    # app/secret_files.py). GOAL_COACH_DB_AUTH=entra logs in with the workload identity instead and the URL holds no secret (app/db_auth.py).
    # Local development and tests only: bring the schema up to date at startup. Off by default; the server
    # path is the migration Job (`python -m app.migrate`) and startup then only checks the schema is current.
    db_auth: str = field(default_factory=lambda: auth_mode(os.environ))  # password | entra (app/db_auth.py)
    auto_migrate: bool = field(default_factory=lambda: os.environ.get("GOAL_COACH_AUTO_MIGRATE", "").strip() == "1")
    # A coach session (its transcript, in the database) is deleted after this many hours without a turn.
    coach_session_ttl_hours: float = field(default_factory=lambda: float(os.environ.get("GOAL_COACH_SESSION_TTL_HOURS") or 24))

    # -- Sign-in, kill switch and rate limits (PR: OIDC). Additive block. --
    # OIDC sign-in (app/signin.py): None unless OIDC_MODE is live or mock. Configured, the demo persona header is refused.
    signin: SignInConfig | None = field(default_factory=lambda: load_signin(os.environ))
    # How long a replica keeps the kill switch's value before reading the row again (15 to 30 s in production).
    coach_mode_cache_seconds: float = field(default_factory=lambda: float(os.environ.get("GOAL_COACH_MODE_CACHE_SECONDS") or 20))
    # Per-user limits, requests per minute, counted in the shared database; 0 turns one off. Only when sign-in is configured.
    rate_limit_api_per_minute: int = field(default_factory=lambda: int(os.environ.get("GOAL_COACH_RATE_API_PER_MINUTE") or 300))
    rate_limit_coach_per_minute: int = field(default_factory=lambda: int(os.environ.get("GOAL_COACH_RATE_COACH_PER_MINUTE") or 30))

    @property
    def docs_enabled(self) -> bool:
        return self.app_env in ("local", "demo")

    def __post_init__(self) -> None:
        if self.db_auth == "entra":
            check_entra_url(make_url(self.db_url))  # a password, UID/PWD or Encrypt=no in an Entra URL stops startup
        check_azure_env(os.environ)  # outside local: no Azure client secret or certificate password in the environment
        if not 0 <= self.coach_mode_cache_seconds <= 30:
            raise ValueError("GOAL_COACH_MODE_CACHE_SECONDS must be between 0 and 30.")
        if self.rate_limit_api_per_minute < 0 or self.rate_limit_coach_per_minute < 0:
            raise ValueError("The rate limits must be 0 (off) or more.")
        if self.audit_retention_months < MIN_AUDIT_RETENTION_MONTHS:
            raise ValueError(f"AUDIT_RETENTION_MONTHS must be at least {MIN_AUDIT_RETENTION_MONTHS}.")
        if self.auto_migrate and (os.environ.get("GOAL_COACH_ENV") or "local").strip().lower() not in ("local", "demo"):
            raise ValueError("GOAL_COACH_AUTO_MIGRATE is for local development and tests: on a server the schema comes from the migration Job.")
        if self.coach_session_ttl_hours <= 0:
            raise ValueError("GOAL_COACH_SESSION_TTL_HOURS must be positive.")
        if self.coach_mode not in ("scripted", "live"):
            raise ValueError("GOAL_COACH_MODE must be 'scripted' or 'live'.")
        if self.telemetry_exporter not in ("none", "console", "otlp"):
            raise ValueError("TELEMETRY_EXPORTER must be 'none', 'console' or 'otlp'.")
