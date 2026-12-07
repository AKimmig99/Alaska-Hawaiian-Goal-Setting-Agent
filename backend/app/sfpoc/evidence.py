"""The evidence folder: what `sf:poc` records about a run, and what it never does.

Assume preview may be a production copy. So by default a run records SHAPE, not values: field names,
JSON types, MaxLength, status codes, counts, and response headers with Authorization (and cookies)
stripped. Values are recorded only for goals the named test user CREATED IN THIS RUN. For anyone else's
records: counts and hashed ids only. Tokens, assertions, keys and Authorization headers never reach the
folder, the console or a log (tests/test_telemetry.py's canary test reads the files a run writes).

Each run writes `<UTC stamp>-<command>.md` and `.json` to a git-ignored local folder (default
`evidence/sf-poc/`). Keep it on an encrypted disk; delete it after filing (`sf:poc purge-evidence`).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

# Response headers never written down: credentials and session state.
HEADER_DENY = frozenset({"authorization", "proxy-authorization", "set-cookie", "cookie", "x-csrf-token", "www-authenticate", "proxy-authenticate"})
# Query parameters whose VALUE is only a field list or a paging number, so it is kept; every other value is dropped.
QUERY_KEEP = frozenset({"$select", "$expand", "$top", "$skip", "$format", "$orderby", "customPageSize", "$count", "$inlinecount"})
RATE_HINT = re.compile(r"rate|limit|retry|quota|version|throttl", re.I)
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_KEY = re.compile(r"\((\d+)L?\)")
STAMP = "%Y%m%dT%H%M%SZ"
OURS = re.compile(r"^\d{8}T\d{6}Z(-\d+)?-(check|roundtrip|read-surface|sensitive|write-path)\.(md|json)$")


def endpoint_shape(path: str) -> str:
    """The path with every quoted literal and numeric key replaced: `/odata/v2/User('<s>')`, `Goal_7(<id>)`."""
    return _KEY.sub("(<id>)", _LITERAL.sub("'<s>'", path))


def query_shape(params: dict[str, str]) -> dict[str, str]:
    out = {}
    for k, v in params.items():
        out[k] = v if k in QUERY_KEEP else (_LITERAL.sub("'<s>'", v) if k == "$filter" else "<omitted>")
    return out


def clean_headers(headers: httpx.Headers) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items() if k.lower() not in HEADER_DENY}


@dataclass
class Call:
    n: int
    method: str
    endpoint: str
    query: dict[str, str]
    status: int | None
    headers: dict[str, str] = field(default_factory=dict)
    bytes: int | None = None
    note: str | None = None


class Evidence:
    """Collects one run's calls and findings, and writes them. Every value that goes in is a shape, a
    count, a status, a hash, or something this run created."""

    def __init__(self, folder: Path, command: str, *, fake: bool, flow: str, host: str, user_id: str, plans: tuple[int, ...], now: datetime | None = None) -> None:
        self.folder, self.command, self.fake = folder, command, fake
        self.started = now or datetime.now(timezone.utc)
        self._salt = secrets.token_bytes(16)  # per run, never written: hashes can't be matched across runs or guessed from a user list
        self.header = {"command": command, "mode": "FAKE (in-process, no network)" if fake else "PREVIEW (real calls)", "token_flow": flow, "api_host": host, "test_user": self.hid(user_id), "plans": list(plans)}
        self.calls: list[Call] = []
        self.steps: list[dict] = []
        self.findings: dict = {}
        self.created: list[dict] = []  # goals THIS run created: the only records whose values may be kept

    def hid(self, value: object) -> str:
        """A short hash of an id: lets a reader see 'the same id twice' without learning the id."""
        return "h:" + hashlib.sha256(self._salt + str(value).encode()).hexdigest()[:10]

    # -- recording ------------------------------------------------------------------------------

    def record(self, response: httpx.Response, note: str | None = None) -> Call:
        req = response.request
        call = Call(
            n=len(self.calls) + 1,
            method=req.method,
            endpoint=endpoint_shape(urlsplit(str(req.url)).path),
            query=query_shape(dict(req.url.params)),
            status=response.status_code,
            headers=clean_headers(response.headers),
            bytes=len(response.content) if response.is_closed or response.content is not None else None,
            note=note,
        )
        self.calls.append(call)
        return call

    def step(self, name: str, status: str, detail: str) -> None:
        self.steps.append({"name": name, "status": status, "detail": detail})

    def limitations(self) -> dict[str, str]:
        """Rate-limit, retry and version headers seen on any call (names and values: they describe the service)."""
        seen: dict[str, str] = {}
        for c in self.calls:
            for k, v in c.headers.items():
                if RATE_HINT.search(k):
                    seen.setdefault(k, v)
        return seen

    # -- writing --------------------------------------------------------------------------------

    def to_json(self) -> dict:
        return {
            **self.header,
            "started_utc": self.started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "shape_only": True,
            "steps": self.steps,
            "findings": self.findings,
            "created_in_this_run": self.created,
            "limitations_seen": self.limitations(),
            "calls": [c.__dict__ for c in self.calls],
        }

    def to_markdown(self) -> str:
        j = self.to_json()
        out = [
            f"# sf:poc `{self.command}`: {j['started_utc']}",
            "",
            f"- Mode: **{j['mode']}**; token flow `{j['token_flow']}`; API host `{j['api_host']}`",
            f"- Test user (hashed): `{j['test_user']}`; goal plan(s): {', '.join(map(str, j['plans']))}",
            *([f"- Write consent (who, date, channel): **{j['write_consent']}**"] if j.get("write_consent") else []),
            "- **Shape only.** Field names, types, MaxLength, statuses, counts, hashed ids. No tokens, assertions, keys or Authorization headers. Values appear only for goals this run created.",
            "",
            "## Steps",
            "",
            "| Step | Result | Detail |",
            "|---|---|---|",
            *[f"| {s['name']} | {s['status']} | {_cell(s['detail'])} |" for s in self.steps],
            "",
        ]
        out += _findings_md(self.findings)
        if self.created:
            out += ["## Goals this run created", "", "```json", json.dumps(self.created, indent=2, sort_keys=True), "```", ""]
        lim = self.limitations()
        out += ["## Preview limitations seen (rate-limit, retry, version headers)", ""]
        out += [f"- `{k}: {v}`" for k, v in sorted(lim.items())] or ["- none seen"]
        out += ["", "## Calls (Authorization stripped; query values omitted except field lists)", "", "| # | Method | Endpoint | Query | Status | Bytes |", "|---|---|---|---|---|---|"]
        for c in self.calls:
            q = ", ".join(f"{k}={v}" if v != "<omitted>" else k for k, v in c.query.items())
            out.append(f"| {c.n} | {c.method} | `{c.endpoint}` | {_cell(q)} | {c.status} | {c.bytes} |")
        out.append("")
        return "\n".join(out)

    def write(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        stamp, n = self.started.strftime(STAMP), 1
        stem = f"{stamp}-{self.command}"
        while (self.folder / f"{stem}.md").exists() or (self.folder / f"{stem}.json").exists():  # never overwrite another run's report
            n += 1
            stem = f"{stamp}-{n}-{self.command}"
        md = self.folder / f"{stem}.md"
        (self.folder / f"{stem}.json").write_text(json.dumps(self.to_json(), indent=2, sort_keys=True), encoding="utf-8")
        md.write_text(self.to_markdown(), encoding="utf-8")
        return md


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _findings_md(findings: dict) -> list[str]:
    out: list[str] = []
    for title, body in findings.items():
        out += [f"## {title}", ""]
        if isinstance(body, list) and body and all(isinstance(r, dict) for r in body):
            cols = list(dict.fromkeys(k for r in body for k in r))
            out += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            out += ["| " + " | ".join(_cell(r.get(c, "")) for c in cols) + " |" for r in body]
        else:
            out += ["```json", json.dumps(body, indent=2, sort_keys=True), "```"]
        out.append("")
    return out


def purge(folder: Path) -> list[str]:
    """Deletes only the files sf:poc wrote (dated .md and .json) from the evidence folder. Returns their names."""
    if not folder.is_dir():
        return []
    gone = []
    for p in sorted(folder.iterdir()):
        if p.is_file() and OURS.match(p.name):
            p.unlink()
            gone.append(p.name)
    return gone
