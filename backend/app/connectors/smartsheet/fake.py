"""An in-process fake of the Smartsheet API 2.0 endpoints the connector uses (mock mode, tests).

Behaves like the documented API where it matters: Bearer auth, only the requested `columnIds`
come back, `/sheets/{id}/version` returns just the version, columns carry `contactOptions` (as the
real API does, so tests prove the client drops them), and a page past the last
returns the last page again (so clients must stop on totalRowCount). Errors use Smartsheet's
`{errorCode, message, refId}` body. Tests can inject one-shot faults.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

FIXTURES = Path(__file__).with_name("fixtures")
_SHEET = re.compile(r"^/2\.0/sheets/(\d+)$")
_COLUMNS = re.compile(r"^/2\.0/sheets/(\d+)/columns$")
_VERSION = re.compile(r"^/2\.0/sheets/(\d+)/version$")


def _load(name: str) -> dict:
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    data.pop("_provenance", None)
    return data


def _err(status: int, code: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"errorCode": code, "message": message, "refId": "mock-ref"})


class FakeSmartsheet:
    def __init__(self, *, access_token: str) -> None:
        self.access_token = access_token
        self.columns = _load("columns.json")
        self.sheet = _load("sheet.json")
        self._faults: list[tuple[str, httpx.Response]] = []

    def inject(self, path_contains: str, response: httpx.Response, times: int = 1) -> None:
        self._faults += [(path_contains, response)] * times

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for i, (needle, response) in enumerate(self._faults):
            if needle in path:
                del self._faults[i]
                return response
        if request.headers.get("Authorization") != f"Bearer {self.access_token}":
            return _err(401, 1002, "Your Access Token is invalid.")
        if request.method != "GET":
            return _err(405, 1047, "Method not supported.")
        params = request.url.params
        if m := _COLUMNS.match(path):
            if m.group(1) != str(self.sheet["id"]):
                return _err(404, 1006, "Not Found.")
            return httpx.Response(200, json=self.columns)
        if m := _VERSION.match(path):
            if m.group(1) != str(self.sheet["id"]):
                return _err(404, 1006, "Not Found.")
            return httpx.Response(200, json={"version": self.sheet["version"]})
        if m := _SHEET.match(path):
            if m.group(1) != str(self.sheet["id"]):
                return _err(404, 1006, "Not Found.")
            return httpx.Response(200, json=self._sheet_page(params))
        return _err(404, 1006, "Not Found.")

    def _sheet_page(self, params) -> dict:
        wanted = {int(c) for c in params.get("columnIds", "").split(",") if c.strip().isdigit()}
        cols = [c for c in self.columns["data"] if not wanted or c["id"] in wanted]
        rows = []
        for r in self.sheet["rows"]:
            rows.append({**r, "cells": [c for c in r["cells"] if not wanted or c["columnId"] in wanted]})
        size = int(params.get("pageSize", "100") or 100)
        pages = max(1, -(-len(rows) // size))
        page = min(max(1, int(params.get("page", "1") or 1)), pages)  # past the last page: the last page
        body = {k: v for k, v in self.sheet.items() if k != "rows"}
        return {**body, "columns": cols, "rows": rows[(page - 1) * size : page * size]}
