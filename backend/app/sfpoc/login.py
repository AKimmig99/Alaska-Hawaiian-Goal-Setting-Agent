"""Getting a real user's IAS token for the POC: authorization code + PKCE through a browser.

The CLI opens the IAS sign-in page, the person signs in (through PingFederate, as in production),
and IAS redirects to http://localhost:<port>/callback, where a one-shot listener catches the code.
The id_token (default) or the access token (`want="access"`) is what the exchange takes as its `assertion`: the SF API
guide uses the id_token, SAP KBA 3532791 the access token, so the POC can try both.

The temporary IAS test application needs the redirect URI registered exactly as printed by the CLI.
Nothing from the redirect is ever printed: not the code, the state, nor the tokens.
"""

from __future__ import annotations

import hashlib
import http.server
import secrets
import threading
import webbrowser
from collections.abc import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ..connectors.errors import ConnectorError, Unavailable
from ..connectors.successfactors.ias_exchange import CLIENT_ASSERTION_TYPE, IasClient, b64url, client_assertion, jwt_claims

NAME = "successfactors"
LOGIN_TIMEOUT_S = 180.0
CALLBACK_PATH = "/callback"

OpenBrowser = Callable[[str], object]

_DONE = b"<html><body><p>Signed in. You can close this tab and return to the terminal.</p></body></html>"
_FAIL = b"<html><body><p>Sign-in did not complete. Return to the terminal.</p></body></html>"


def redirect_uri(port: int) -> str:
    return f"http://localhost:{port}{CALLBACK_PATH}"


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge) per RFC 7636."""
    verifier = b64url(secrets.token_bytes(48))
    return verifier, b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def authorize_url(ias_url: str, client_id: str, port: int, scope: str, challenge: str, state: str, nonce: str) -> str:
    query = urlencode(
        {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri(port), "scope": scope, "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "nonce": nonce}
    )
    return f"{ias_url}/oauth2/authorize?{query}"


class _Catcher(http.server.BaseHTTPRequestHandler):
    server: _OneShot

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        ok = parts.path == CALLBACK_PATH and secrets.compare_digest(q.get("state", ""), self.server.state) and "code" in q and "error" not in q
        if parts.path == CALLBACK_PATH:
            self.server.result = q.get("code") if ok else None
            self.server.error = None if ok else (q.get("error") if q.get("error", "") in {"access_denied", "invalid_request", "login_required", "server_error"} else "bad-callback")
            self.server.done.set()
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(_DONE if ok else _FAIL)

    def log_message(self, format: str, *args: object) -> None:  # the request line holds the code
        pass


class _OneShot(http.server.HTTPServer):
    def __init__(self, port: int, state: str) -> None:
        super().__init__(("127.0.0.1", port), _Catcher)
        self.state = state
        self.result: str | None = None
        self.error: str | None = None
        self.done = threading.Event()


def catch_code(port: int, state: str, start: Callable[[], object], timeout_s: float = LOGIN_TIMEOUT_S) -> str:
    """Listens on 127.0.0.1:<port> (loopback only), calls `start()` (which opens the browser), and
    returns the authorization code. ConnectorError with a fixed code on any other outcome."""
    try:
        server = _OneShot(port, state)
    except OSError as e:
        raise ConnectorError(NAME, None, "login-port-busy", "the redirect port can't be opened; pick another [login] port") from e
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        start()
        if not server.done.wait(timeout_s):
            raise ConnectorError(NAME, None, "login-timeout", "no sign-in arrived in time")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    if server.result is None:
        raise ConnectorError(NAME, None, f"login-{server.error or 'failed'}", "the sign-in was refused or the redirect was not ours")
    return server.result


def sign_in(
    http: httpx.Client,
    *,
    ias_url: str,
    client_id: str,
    port: int,
    scope: str,
    open_browser: OpenBrowser = webbrowser.open,
    confidential: IasClient | None = None,
    announce: Callable[[str], None] = print,
    timeout_s: float = LOGIN_TIMEOUT_S,
    want: str = "id",
) -> str:
    """Runs the code + PKCE login and returns the person's id_token (`want="access"`: their access token, which must be a JWT). `confidential`: redeem the code
    with a private-key JWT (the login uses the main client); otherwise it is a public client."""
    verifier, challenge = pkce_pair()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    url = authorize_url(ias_url, client_id, port, scope, challenge, state, nonce)

    def start() -> None:
        announce(f"Opening your browser to sign in to IAS. Redirect URI: {redirect_uri(port)}")
        if not open_browser(url):
            announce("The browser did not open by itself. Open this address yourself:")
            announce(url)  # holds a PKCE challenge, a state and a nonce: nothing secret

    code = catch_code(port, state, start, timeout_s)
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(port), "client_id": client_id, "code_verifier": verifier}
    if confidential is not None:
        form |= {"client_assertion_type": CLIENT_ASSERTION_TYPE, "client_assertion": client_assertion(confidential)}
    try:
        r = http.post(f"{ias_url}/oauth2/token", data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        raise Unavailable(NAME, None, "login-token-transport", type(e).__name__) from e
    if not r.is_success:
        raise ConnectorError(NAME, r.status_code, "login-code-refused", "IAS refused the authorization code")
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    id_token = body.get("id_token") if isinstance(body, dict) else None
    if not isinstance(id_token, str):
        raise ConnectorError(NAME, r.status_code, "login-no-id-token", "the reply had no id_token: the test application needs the openid scope")
    try:
        if jwt_claims(id_token).get("nonce") != nonce:  # always checked: it proves the redirect was for our request
            raise ConnectorError(NAME, r.status_code, "login-bad-nonce", "the id_token's nonce isn't ours")
    except ValueError:
        raise ConnectorError(NAME, r.status_code, "login-bad-id-token", "the id_token isn't a JWT") from None
    if want == "id":
        return id_token
    access = body.get("access_token")
    try:
        jwt_claims(access if isinstance(access, str) else "")
    except ValueError:
        raise ConnectorError(NAME, r.status_code, "login-access-token-not-jwt", "the sign-in's access token isn't a JWT: set Access Token Format = JWT on the application") from None
    return access
