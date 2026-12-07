"""The Microsoft Graph client for the team-goals workbook. Mock and live run this.

App-only (client credentials), called by the refresh job; the credential lives on the job side only
(LLD-04). Learn: https://learn.microsoft.com/en-us/graph/auth-v2-service
1. POST {login}/{tenant}/oauth2/v2.0/token  grant_type=client_credentials, scope=.../.default,
   with a client secret or a certificate-signed client assertion.
2. GET /sites/{host}:{path}                  -> site id
3. GET /sites/{site}/drive/root:/{file}       -> driveItem: id, eTag, lastModifiedDateTime, webUrl
4. GET /sites/{site}/drive/items/{id}/content -> 302 to a short-lived pre-authenticated URL;
   with If-None-Match: {eTag}, 304 when unchanged. The download URL takes no auth header.
Errors are `{"error": {"code", "message", "innerError": {"request-id", "date"}}}`; code against
`code`, never `message`. 429/503 honour Retry-After; 401/403/404 are not retried.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from ..errors import ConnectorError, RateLimited, Unavailable
from ..http import Sleeper, retry_after_seconds
from ..smartsheet.domain import SourceProvenance
from .domain import TeamGoalsSnapshot
from .xlsx import parse_workbook

NAME = "graph"
SCOPE = "https://graph.microsoft.com/.default"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def client_assertion(client_id: str, token_url: str, key_pem: bytes, cert_pem: bytes) -> str:
    """A certificate credential: a JWT signed RS256, with the cert's SHA-1 thumbprint as x5t."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    cert = x509.load_pem_x509_certificate(cert_pem)
    thumb = hashlib.sha1(cert.public_bytes(serialization.Encoding.DER)).digest()  # noqa: S324 - x5t is defined as SHA-1
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "x5t": _b64url(thumb)}
    claims = {"aud": token_url, "iss": client_id, "sub": client_id, "jti": str(uuid.uuid4()), "nbf": now, "iat": now, "exp": now + 600}
    signing_input = f"{_b64url(json.dumps(header).encode())}.{_b64url(json.dumps(claims).encode())}".encode()
    key = serialization.load_pem_private_key(key_pem, password=None)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]
    return f"{signing_input.decode()}.{_b64url(signature)}"


class GraphClient:
    def __init__(
        self,
        http: httpx.Client,
        *,
        login_base_url: str,
        tenant_id: str,
        client_id: str,
        client_secret: str | None = None,
        cert: tuple[bytes, bytes] | None = None,
        columns: dict[str, str],
        sleeper: Sleeper = time.sleep,
        attempts: int = 3,
        mock: bool = False,
    ) -> None:
        self.http = http
        self.token_url = f"{login_base_url}/{tenant_id}/oauth2/v2.0/token"
        self.client_id = client_id
        self._secret = client_secret
        self._cert = cert
        self.columns = columns
        self.sleep = sleeper
        self.attempts = attempts
        self.mock = mock
        self._token: str | None = None

    def token(self) -> str:
        if self._token:
            return self._token
        form = {"grant_type": "client_credentials", "client_id": self.client_id, "scope": SCOPE}
        if self._secret:
            form["client_secret"] = self._secret
        elif self._cert:
            form["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
            form["client_assertion"] = client_assertion(self.client_id, self.token_url, *self._cert)
        try:
            r = self.http.post(self.token_url, data=form)
        except httpx.HTTPError as e:
            raise Unavailable(NAME, None, "token-transport", type(e).__name__) from e
        if not r.is_success:
            code = (_json(r) or {}).get("error", "token-error") if isinstance(_json(r), dict) else "token-error"
            raise ConnectorError(NAME, r.status_code, str(code), "the token request was refused")
        self._token = r.json()["access_token"]
        return self._token

    def _send(self, method: str, url: str, *, headers: dict | None = None, auth: bool = True) -> httpx.Response:
        for attempt in range(1, self.attempts + 1):
            h = dict(headers or {})
            if auth:
                h["Authorization"] = f"Bearer {self.token()}"
            try:
                r = self.http.request(method, url, headers=h)
            except httpx.TimeoutException as e:
                if attempt < self.attempts:
                    self.sleep(2.0**attempt)
                    continue
                raise Unavailable(NAME, None, "timeout", "the request timed out") from e
            except httpx.TransportError as e:
                raise Unavailable(NAME, None, "transport", type(e).__name__) from e
            if r.status_code in (200, 302, 304):
                return r
            code = _error_code(r)
            if r.status_code in (429, 503, 509):
                wait = retry_after_seconds(r, 2.0**attempt)
                if attempt < self.attempts:
                    self.sleep(wait)
                    continue
                raise RateLimited(NAME, retry_after=wait, code=code)
            if r.status_code >= 500 and attempt < self.attempts:
                self.sleep(2.0**attempt)
                continue
            if r.status_code in (401, 403, 404) or r.status_code >= 500:
                raise Unavailable(NAME, r.status_code, code, "the file couldn't be read")
            raise ConnectorError(NAME, r.status_code, code, "the request was refused")
        raise Unavailable(NAME, None, "exhausted", "gave up after retries")  # pragma: no cover

    def site_id(self, host: str, path: str) -> str:
        return self._send("GET", f"/sites/{host}:{quote(path)}").json()["id"]

    def item(self, site_id: str, item_path: str) -> dict:
        return self._send("GET", f"/sites/{site_id}/drive/root:/{quote(item_path)}").json()

    def content(self, site_id: str, item_id: str, if_none_match: str | None = None) -> bytes | None:
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        return self._body(self._send("GET", f"/sites/{site_id}/drive/items/{item_id}/content", headers=headers))

    def _body(self, r: httpx.Response) -> bytes | None:
        if r.status_code == 304:
            return None
        if r.status_code == 302:
            location = r.headers.get("Location")
            if not location:
                raise Unavailable(NAME, 302, "no-location", "the download link was missing")
            # Pre-authenticated, short-lived URL: no Authorization header.
            r = self._send("GET", location, auth=False)
        return r.content

    # The document library (job-description reader, graph/library.py): drive-level reads, same auth, retries and errors.
    def get_json(self, url: str) -> dict:
        """GET a Graph path (relative to the base URL) or an absolute URL, as JSON. The caller vets absolute URLs."""
        body = _json(self._send("GET", url))
        if not isinstance(body, dict):
            raise Unavailable(NAME, 200, "bad-body", "the reply was not a JSON object")
        return body

    def drive_content(self, drive_id: str, item_id: str, if_none_match: str | None = None) -> bytes | None:
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        return self._body(self._send("GET", f"/drives/{drive_id}/items/{item_id}/content", headers=headers))

    def fetch_snapshot(self, *, site_host: str, site_path: str, item_path: str, sheet_name: str | None, plan_year: int, last_etag: str | None = None) -> TeamGoalsSnapshot | None:
        site = self.site_id(site_host, site_path)
        meta = self.item(site, item_path)
        data = self.content(site, meta["id"], if_none_match=last_etag)
        if data is None:
            return None
        goals, rejected = parse_workbook(
            data, self.columns, sheet_name=sheet_name, plan_year=plan_year, item_id=meta["id"],
            source_url=meta.get("webUrl", ""), source_modified=meta.get("lastModifiedDateTime"),
        )
        provenance = SourceProvenance(
            source="graph-excel",
            source_ref=meta["id"],
            source_name=meta.get("name", ""),
            source_version=meta.get("eTag", ""),
            source_modified_at=meta.get("lastModifiedDateTime"),
            retrieved_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            mock=self.mock,
        )
        return TeamGoalsSnapshot(plan_year, tuple(goals), provenance, tuple(rejected))


def _json(r: httpx.Response):
    try:
        return r.json()
    except ValueError:
        return None


def _error_code(r: httpx.Response) -> str:
    body = _json(r)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        inner = err.get("innerError") or {}
        return str(inner.get("code") or err.get("code") or r.status_code)
    return str(r.status_code)
