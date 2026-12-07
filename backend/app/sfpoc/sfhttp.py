"""The few OData v2 calls the POC makes, as one person, with the access token. Every call is recorded
(shape only) when an Evidence is attached."""

from __future__ import annotations

import httpx

from .evidence import Evidence


class SfOData:
    def __init__(self, http: httpx.Client, base_url: str, token: str, evidence: Evidence | None = None) -> None:
        self.http, self.base, self.evidence = http, base_url, evidence
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def request(self, method: str, path: str, *, note: str | None = None, headers: dict[str, str] | None = None, **kw) -> httpx.Response:
        r = self.http.request(method, f"{self.base}{path}", headers={**self._headers, **(headers or {})}, **kw)
        if self.evidence is not None:
            self.evidence.record(r, note)
        return r

    def follow(self, url: str, *, note: str | None = None) -> httpx.Response:
        """GET a server-paging `__next` link exactly as given, but only on the API server's own origin."""
        u, b = httpx.URL(url), httpx.URL(self.base)
        if u.is_absolute_url and (u.scheme, u.host, u.port) != (b.scheme, b.host, b.port):
            raise ValueError("a paging link pointed outside the API server")
        return self.request("GET", u.raw_path.decode("ascii"), note=note)
