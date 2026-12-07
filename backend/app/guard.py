"""Two refusals that apply to every /api request while sign-in is configured (the cookie session exists):

- **The demo persona header is refused** (400), whatever the route, the coach mode or the environment. A header that
  once stood in for sign-in must never stand in for it again.
- **CSRF.** A state-changing request (anything but GET, HEAD, OPTIONS) must carry the custom header
  `X-Goal-Coach-CSRF` (a cross-site page can't add a custom header without a CORS preflight, which this app never
  answers) **and** an `Origin` that is one of the allowed origins (the redirect URI's own, plus
  GOAL_COACH_ALLOWED_ORIGINS). The cookie is SameSite=Lax as well; these are the second and third layers. Without
  sign-in there is no cookie to ride on, so neither check applies and the demo works as it always did.
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .identity import PERSONA_HEADER_REFUSED
from .signin import CSRF_HEADER, SignInConfig

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_REFUSED = "That request was refused."


class SignInGuard:
    def __init__(self, app: ASGIApp, cfg: SignInConfig) -> None:
        self.app, self._origins, self._header = app, cfg.allowed_origins, CSRF_HEADER.lower().encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api"):
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        if b"x-demo-persona" in headers:
            await JSONResponse({"detail": PERSONA_HEADER_REFUSED}, status_code=400)(scope, receive, send)
            return
        if scope["method"] not in SAFE_METHODS:
            origin = headers.get(b"origin", b"").decode("latin-1").lower().rstrip("/")
            if not headers.get(self._header) or origin not in self._origins:
                await JSONResponse({"detail": CSRF_REFUSED}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)
