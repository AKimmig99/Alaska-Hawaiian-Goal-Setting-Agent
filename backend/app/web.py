"""The FastAPI app: /api, plus the built React bundle when it exists, from one origin."""

from __future__ import annotations

import asyncio
import logging
import os
import httpx
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import logguard, telemetry
from .telemetry import audit
from .api.routes import router
from .api.connector_routes import connector_router
from .api.team_routes import team_router
from .api.admin import admin_router
from .auth_routes import auth_router, me_router
from .coach.reference import PLAN_YEAR
from .coach.scripted import scripted_coach_factory
from .coach.sessions import SessionStore
from .db import check_audit_denied, open_engine
from .guard import SignInGuard
from .killswitch import ModeStore, effective_mode
from .migrate import is_current
from .mock_idp import MockIdp, mock_idp_router
from .pilot import PilotList
from .oidc import OidcClient, OidcError, load_client_key
from .ratelimit import RateLimiter
from .server_sessions import ServerSessions
from .health import health_router
from .drafts import DraftRepo
from .revisions import RevisionRepo
from .rolecontext.matching import load_aliases
from .rolecontext.mock_seed import seed_mock_role_contexts
from .rolecontext.store import RoleContextRepo
from .connectors.registry import Connectors
from .security_headers import SecurityHeaders
from .settings import Settings


MAX_BODY_BYTES = 64 * 1024
TOO_LARGE = "That request is too large."
SERVER_ERROR = "Something went wrong. Try again."
log = logging.getLogger("goal_coach.web")


class ContentFreeErrors:
    """An unhandled error becomes a plain 500 and one log line naming the exception's class only.

    Without this, Starlette and uvicorn log the traceback, whose message can carry goal text or model
    output (G-12: no content in exception messages that reach a log). The error is not re-raised, so
    nothing further up logs it. If the response had already started, the connection just closes.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked)
        except Exception as e:  # noqa: BLE001 - every unhandled error, logged by class only
            log.error("unhandled error: %s", type(e).__name__)
            if telemetry.current_session_id() is not None:  # it was a coach turn: say so in the audit log (fail open)
                audit.emit("turn_failed", {"app.status_class": "5xx", "error.type": telemetry.error_type_name(e)}, session_id=telemetry.current_session_id())
            if not started:
                await JSONResponse({"detail": SERVER_ERROR}, status_code=500)(scope, receive, send)


class RedactAuthCallback(logging.Filter):
    """uvicorn's access log prints the request line, and the sign-in callback's query holds the authorization code and
    the state. Both are single use, but neither belongs in a log: the query is dropped from that one path."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and args[2].startswith("/api/auth/callback"):
            record.args = (*args[:2], args[2].split("?", 1)[0] + "?<redacted>", *args[3:])
        return True


class BodyCap:
    """Refuse request bodies over MAX_BODY_BYTES, whether or not they declare a Content-Length.

    A declared length over the cap is refused before the app runs. Otherwise the body is
    counted as it is read (this covers chunked uploads): past the cap, reading raises a 413,
    which FastAPI re-raises from body parsing and renders as a normal error. Responses are
    untouched; only `receive` is wrapped.
    """

    def __init__(self, app: ASGIApp, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.limit):
            await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)
            return
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise HTTPException(413, TOO_LARGE)
            return message

        await self.app(scope, counted, send)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    telemetry.check_environment(os.environ)  # no library may be told to capture message content (G-12)
    if not any(isinstance(f, RedactAuthCallback) for f in logging.getLogger("uvicorn.access").filters):
        logging.getLogger("uvicorn.access").addFilter(RedactAuthCallback())
    logguard.install()  # httpx request queries and signxml/httpcore detail carry the person's id: a filter, not just a level
    signin = settings.signin
    mock_idp: MockIdp | None = None
    client_key = None
    if signin is not None and signin.mock:
        # The mock provider is this process: it trusts the key the app generates here, like a registered client's key.
        from cryptography.hazmat.primitives.asymmetric import rsa

        client_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        mock_idp = MockIdp(signin, client_key.public_key())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Off by default; on, a private provider behind the G-12 allow-list (app/telemetry/).
        telemetry.init(settings.telemetry_exporter, environment=settings.telemetry_environment)
        # No create_all here (LLD-05): the schema comes from `python -m app.migrate`, run as a Job. Local
        # development and tests set GOAL_COACH_AUTO_MIGRATE=1 to bring it up to date at startup instead.
        engine = open_engine(settings.db_url, auto_migrate=settings.auto_migrate)
        app.state.engine = engine  # /readyz
        if not is_current(engine):
            engine.dispose()
            raise RuntimeError("The database schema is not up to date: run `python -m app.migrate` first (a Job, not the web app).")
        check_audit_denied(engine, settings.app_env)
        # The append-only audit log (Art 12): app_started, then the anchor, and the anchor daily after that.
        audit.init(engine)
        audit.record_app_started()
        anchor_task = asyncio.create_task(audit.anchor_daily())
        app.state.drafts = DraftRepo(engine)
        app.state.revisions = RevisionRepo(engine)
        # SuccessFactors, Smartsheet and Graph: mock unless configured live (app/connectors/config.py).
        # The engine also carries the Goal_ budget shared with other processes (live only).
        connectors = Connectors.from_env(current_year=PLAN_YEAR, engine=engine)
        connectors.ensure_mock_snapshots()
        app.state.connectors = connectors
        # Per request, as the signed-in person: filed goals and the reporting chain (ADR-005).
        app.state.career_runway_for = connectors.sf.career_runway
        app.state.directory_for = connectors.sf.directory
        # Role descriptions (written by the refresh job) and the title aliases; the mock is seeded when empty.
        app.state.role_contexts = RoleContextRepo(engine)
        app.state.role_aliases = load_aliases()
        if not connectors.sf.live:
            seed_mock_role_contexts(engine)
        app.state.sessions = SessionStore(engine, timedelta(hours=settings.coach_session_ttl_hours))
        # The kill switch row, read through a short cache (app/killswitch.py); and, with sign-in, the shared limits.
        app.state.mode_store = ModeStore(engine, settings.coach_mode, settings.coach_mode_cache_seconds)
        app.state.rate_limiter = (
            RateLimiter(engine, {"api": settings.rate_limit_api_per_minute, "coach": settings.rate_limit_coach_per_minute}) if signin is not None else None
        )
        oidc_http = None
        app.state.server_sessions = ServerSessions(engine)
        app.state.oidc = None
        app.state.pilot = PilotList(signin.pilot_source) if signin is not None and signin.pilot_source else None
        if signin is not None:
            if mock_idp is not None:
                oidc_http = httpx.Client(transport=mock_idp.transport(), timeout=10.0)
                key = client_key
            else:
                try:
                    key = load_client_key(signin.client_key_pem)
                except OidcError:
                    raise RuntimeError("OIDC_CLIENT_KEY_FILE can't be read as an unencrypted PEM private key.") from None
                oidc_http = httpx.Client(timeout=10.0, follow_redirects=False)
            app.state.oidc = OidcClient(signin, oidc_http, key)
        app.state.settings = settings
        app.state.coach_mode = settings.coach_mode
        if settings.coach_mode == "live":
            # Only here does the app reach a model; missing Foundry settings stop startup, named.
            from .coach.live.coach import live_coach_factory

            mode_store, configured = app.state.mode_store, settings.coach_mode

            def model_allowed() -> bool:  # the kill switch, asked again right before each model call
                return effective_mode(mode_store.current(), configured) == "live"

            app.state.make_coach = live_coach_factory(settings.scripted_delay, os.environ, allowed=model_allowed)
        else:
            app.state.make_coach = scripted_coach_factory(settings.scripted_delay)
        app.state.make_scripted_coach = scripted_coach_factory(settings.scripted_delay)  # what the kill switch falls back to
        yield
        if oidc_http is not None:
            oidc_http.close()
        anchor_task.cancel()
        close_coach = getattr(app.state.make_coach, "close", None)  # the live coach's model client
        if close_coach is not None:
            await close_coach()
        connectors.close()
        audit.shutdown()
        engine.dispose()
        telemetry.shutdown()

    # The OpenAPI UI and document are for local and demo only (Settings.app_env).
    docs, schema = ("/api/docs", "/api/openapi.json") if settings.docs_enabled else (None, None)
    app = FastAPI(title="Goal Coach (demo)", lifespan=lifespan, docs_url=docs, openapi_url=schema, redoc_url=None)
    app.state.signin = signin
    app.state.mock_idp = mock_idp
    if signin is not None:
        app.add_middleware(SignInGuard, cfg=signin)  # the persona header refused, CSRF on state-changing requests
    app.add_middleware(BodyCap)
    app.add_middleware(ContentFreeErrors)  # catches whatever the app raises
    app.add_middleware(SecurityHeaders, hsts=settings.app_env != "local", docs_path=docs)  # outermost: also on its 500s

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(me_router)
    if mock_idp is not None:
        app.include_router(mock_idp_router(mock_idp))
    if signin is not None and signin.admin_group:
        app.include_router(admin_router)  # not mounted at all unless a group is configured: 404 otherwise
    app.include_router(router)
    app.include_router(team_router)
    app.include_router(connector_router)
    dist = settings.dist_dir
    if dist is not None and (dist / "index.html").is_file():
        # Last, so /api always wins.
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app


api = create_app()
