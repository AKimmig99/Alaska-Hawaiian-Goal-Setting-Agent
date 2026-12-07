"""Security headers on every response: the API's and the static bundle's (one origin, one policy).

The CSP is written for the bundle `vite build` makes: script, style, font and image files from this origin
only (fonts are self-hosted, `assetsInlineLimit: 0` so no `data:` URI), no inline script or style. PROVISIONAL:
Alaska's own policy isn't known. `npm run test:csp` fails on any violation.
Pure ASGI, so it adds nothing to a response body and never reads a request body.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSP = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "manifest-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "object-src 'none'",
    ]
)
# The OpenAPI UI (local and demo only) loads its scripts from a CDN and runs inline code, so it gets no script
# restrictions; it still can't be framed.
DOCS_CSP = "frame-ancestors 'none'"
HSTS = "max-age=31536000; includeSubDomains"


class SecurityHeaders:
    def __init__(self, app: ASGIApp, *, hsts: bool, docs_path: str | None = None) -> None:
        self.app = app
        self.hsts = hsts
        self.docs_path = docs_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        docs = self.docs_path is not None and scope["path"] == self.docs_path

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in (b"content-security-policy", b"strict-transport-security")]
                headers.append((b"content-security-policy", (DOCS_CSP if docs else CSP).encode()))
                headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"referrer-policy", b"no-referrer"))
                if self.hsts:
                    headers.append((b"strict-transport-security", HSTS.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, with_headers)
