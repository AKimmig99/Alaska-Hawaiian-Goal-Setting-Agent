"""An in-process fake of the Microsoft Graph and Entra endpoints the team-goals connector uses.

Hosts: the login host issues client-credentials tokens; the Graph host resolves the site and the
driveItem, answers /content with a 302 to a pre-authenticated download URL (or 304 for a matching
If-None-Match); the download host returns .xlsx bytes built in memory with openpyxl from
fixtures/team-goals.json (no binary file in git). Errors use Graph's error envelope. Tests can
inject one-shot faults.
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from openpyxl import Workbook

if TYPE_CHECKING:  # type only: the web process reaches this module (registry -> refresh) and must never load fake_library
    from .fake_library import FakeLibrary

FIXTURE = Path(__file__).with_name("fixtures") / "team-goals.json"
DOWNLOAD_HOST = "download.mock.invalid"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _err(status: int, code: str, message: str, headers: dict | None = None) -> httpx.Response:
    inner = {"request-id": "00000000-0000-4000-8000-0000000000aa", "date": "2026-11-12T10:00:00"}
    return httpx.Response(status, json={"error": {"code": code, "message": message, "innerError": inner}}, headers=headers)


def build_xlsx(fixture: dict) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = fixture["sheet"]
    ws.append(fixture["header"])
    for row in fixture["rows"]:
        ws.append([date.fromisoformat(v) if isinstance(v, str) and len(v) == 10 and v[4] == "-" and v[7] == "-" else v for v in row])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class FakeGraph:
    def __init__(self, *, graph_base_url: str, login_base_url: str, tenant_id: str, client_id: str, client_secret: str, library: FakeLibrary | None = None) -> None:
        self.library = library  # the job-description document library (fake_library.py); None: its paths are 404
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.graph = urlsplit(graph_base_url)
        self.login = urlsplit(login_base_url)
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.tokens: set[str] = set()
        self._downloads: set[str] = set()
        self._xlsx = build_xlsx(self.fixture)
        self._faults: list[tuple[str, httpx.Response]] = []

    def inject(self, path_contains: str, response: httpx.Response, times: int = 1) -> None:
        self._faults += [(path_contains, response)] * times

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = unquote(request.url.path)
        for i, (needle, response) in enumerate(self._faults):
            if needle in path:
                del self._faults[i]
                return response
        if host == self.login.hostname:
            return self._token(request, path)
        if host == DOWNLOAD_HOST:
            return self._download(path)
        if host != self.graph.hostname:
            return _err(404, "itemNotFound", "Unknown host.")
        if request.headers.get("Authorization", "").removeprefix("Bearer ") not in self.tokens:
            return _err(401, "InvalidAuthenticationToken", "Access token is empty or invalid.")
        prefix = self.graph.path.rstrip("/")
        if not path.startswith(prefix):
            return _err(404, "itemNotFound", "Not found.")
        rel = path[len(prefix) :]
        site, item = self.fixture["site"], self.fixture["item"]
        if rel == f"/sites/{site['host']}:{site['path']}":
            return httpx.Response(200, json={"id": site["id"], "name": "mock-strategy", "webUrl": f"https://{site['host']}{site['path']}"})
        if rel == f"/sites/{site['id']}/drive/root:/{item['path']}":
            body = {k: item[k] for k in ("id", "name", "eTag", "cTag", "lastModifiedDateTime", "webUrl", "size")}
            body["file"] = {"mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
            return httpx.Response(200, json=body)
        if rel == f"/sites/{site['id']}/drive/items/{item['id']}/content":
            if request.headers.get("If-None-Match") == item["eTag"]:
                return httpx.Response(304)
            token = uuid.uuid4().hex
            self._downloads.add(token)
            return httpx.Response(302, headers={"Location": f"https://{DOWNLOAD_HOST}/download/{token}"})
        if self.library is not None:
            response = self.library.handle(rel, request, f"{self.graph.scheme}://{self.graph.netloc}")
            if response is not None:
                return response
        return _err(404, "itemNotFound", "The resource could not be found.")

    def _token(self, request: httpx.Request, path: str) -> httpx.Response:
        if request.method != "POST" or path != f"/{self.tenant_id}/oauth2/v2.0/token":
            return httpx.Response(404, json={"error": "invalid_request"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        ok = (
            form.get("grant_type") == "client_credentials"
            and form.get("client_id") == self.client_id
            and form.get("scope") == "https://graph.microsoft.com/.default"
            and form.get("client_secret") == self.client_secret
        )
        if not ok:
            return httpx.Response(401, json={"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided.", "error_codes": [7000215]})
        token = f"mock-graph-{uuid.uuid4().hex}"
        self.tokens.add(token)
        return httpx.Response(200, json={"token_type": "Bearer", "expires_in": 3599, "access_token": token})

    def _download(self, path: str) -> httpx.Response:
        token = path.rsplit("/", 1)[-1]
        if self.library is not None:
            data = self.library.take_download(token)
            if data is not None:
                return httpx.Response(200, content=data, headers={"Content-Type": DOCX_MIME})
        if token not in self._downloads:
            return _err(401, "unauthenticated", "Download link expired.")
        self._downloads.discard(token)
        return httpx.Response(200, content=self._xlsx, headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
