"""The Smartsheet REST 2.0 client for the enterprise goals sheet. Mock and live run this.

Job-called: the refresh job builds it with a raw API access token (Smartsheet's OAuth is 3-legged
only, so an unattended job uses a token from a dedicated account shared Viewer on the one sheet).

Requests, serial (concurrent requests on one sheet cause 4004):
1. GET /sheets/{id}/version                      -> {"version": n}; unchanged since the last
   snapshot means nothing else is read ("Get sheet version ... without loading the entire sheet").
2. GET /sheets/{id}/columns?includeAll=true       -> resolve configured titles to column ids. Only
   id, index, title, type and primary are kept: `contactOptions` (names and emails) is dropped here.
3. GET /sheets/{id}?columnIds=...&page=&pageSize= -> rows; stop on totalRowCount, because asking
   for a page past the last returns the last page again.
Only mapped columns are requested, so contact (owner) cells are never received.

Errors are `{errorCode, message, refId}`. 4xx is never retried automatically; 4001/4002/4004 and
5xx back off; 429 (errorCode 4003) waits at least 60 s (Retry-After isn't documented; honour it
if present).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx

from ..errors import ConnectorError, RateLimited, Unavailable
from ..http import Sleeper, retry_after_seconds
from .domain import EnterprisePlan, SourceProvenance
from .normalise import build_plan, records, resolve_columns

NAME = "smartsheet"
RETRYABLE_CODES = {4000, 4001, 4002, 4004}
# What we keep of a column. Everything else (notably contactOptions: names and emails) is dropped
# the moment the response is read.
COLUMN_KEYS = ("id", "index", "title", "type", "primary")


class SmartsheetClient:
    def __init__(self, http: httpx.Client, access_token: str, *, columns: dict[str, str], sleeper: Sleeper = time.sleep, page_size: int = 100, attempts: int = 3, mock: bool = False) -> None:
        self.http = http
        self._token = access_token
        self.columns = columns
        self.sleep = sleeper
        self.page_size = page_size
        self.attempts = attempts
        self.mock = mock

    def _get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(1, self.attempts + 1):
            try:
                r = self.http.get(path, params=params, headers={"Authorization": f"Bearer {self._token}"})
            except httpx.TimeoutException as e:
                if attempt < self.attempts:
                    self.sleep(2.0**attempt)
                    continue
                raise Unavailable(NAME, None, "timeout", "the request timed out") from e
            except httpx.TransportError as e:
                raise Unavailable(NAME, None, "transport", type(e).__name__) from e
            if r.is_success:
                return r.json()
            body = _json(r)
            code = body.get("errorCode") if isinstance(body, dict) else None
            if r.status_code == 429 or code == 4003:
                wait = max(retry_after_seconds(r, 60.0), 60.0)
                if attempt < self.attempts:
                    self.sleep(wait)
                    continue
                raise RateLimited(NAME, retry_after=wait, code="4003")
            if r.status_code >= 500 or code in RETRYABLE_CODES:
                if attempt < self.attempts:
                    self.sleep(2.0**attempt)
                    continue
                raise Unavailable(NAME, r.status_code, str(code or r.status_code), "the service returned an error")
            raise ConnectorError(NAME, r.status_code, str(code or r.status_code), "the request was refused")
        raise Unavailable(NAME, None, "exhausted", "gave up after retries")  # pragma: no cover

    def columns_of(self, sheet_id: str) -> list[dict]:
        out: list[dict] = []
        page = 1
        while True:
            body = self._get(f"/sheets/{sheet_id}/columns", {"includeAll": "true"} if page == 1 else {"page": str(page)})
            out += [{k: c[k] for k in COLUMN_KEYS if k in c} for c in body.get("data", [])]
            if body.get("totalPages", 1) <= page or "pageSize" not in body:
                return out
            page += 1

    def version(self, sheet_id: str) -> str:
        """The sheet's current version, without reading any rows or cells."""
        return str(self._get(f"/sheets/{sheet_id}/version")["version"])

    def rows(self, sheet_id: str, column_ids: list[int]) -> tuple[dict, list[dict]]:
        ids = ",".join(str(c) for c in column_ids)
        page, rows, sheet = 1, [], {}
        while True:
            sheet = self._get(f"/sheets/{sheet_id}", {"columnIds": ids, "page": str(page), "pageSize": str(self.page_size)})
            rows += sheet.get("rows", [])
            total = int(sheet.get("totalRowCount", len(rows)))
            if len(rows) >= total or not sheet.get("rows") or page > 1000:
                return sheet, rows[:total]
            page += 1

    def fetch_enterprise_plan(self, sheet_id: str, plan_year: int, last_version: str | None = None) -> EnterprisePlan | None:
        if last_version is not None and self.version(sheet_id) == str(last_version):
            return None
        column_ids = resolve_columns(self.columns_of(sheet_id), self.columns)
        sheet, rows = self.rows(sheet_id, list(column_ids.values()))
        provenance = SourceProvenance(
            source="smartsheet",
            source_ref=str(sheet.get("id", sheet_id)),
            source_name=str(sheet.get("name", "")),
            source_version=str(sheet.get("version", "")),
            source_modified_at=sheet.get("modifiedAt"),
            retrieved_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            mock=self.mock,
        )
        return build_plan(records(rows, column_ids), plan_year, provenance)


def _json(r: httpx.Response):
    try:
        return r.json()
    except ValueError:
        return None
