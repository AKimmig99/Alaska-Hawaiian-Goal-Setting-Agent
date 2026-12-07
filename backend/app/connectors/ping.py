"""Ping every endpoint of every connector and print what answered.

    python -m app.connectors.ping [--only successfactors|smartsheet|graph] [--as USER] [--manager USER]

Mock mode (the default) runs the real clients, token minting, request building, paging and
parsing against the in-process fakes, so a line saying MOCK ... 200 OK means the whole path works
except the wire. Live mode (a connector configured `<NAME>_MODE=live`) hits the real service.

SuccessFactors acts as one person, and only that person: in mock mode Noor; live, pass
`--as <userId>` (there is no SSO here to say who is signed in). `--manager` names whose direct
reports to list, still read as the `--as` person. Writes are never pinged. Output carries step,
method, path, status, latency and record counts only: no tokens, no payloads. Only the connectors
being pinged have their configuration read (`--only smartsheet` never reads SF_* or GRAPH_*).

RECORDS is the number of records in that reply: OData results or entities, Smartsheet columns or
rows on that page, workbook goals parsed from a download. Token calls and bare version checks show
"-". Exit codes: 0 every step answered, 1 a step failed, 2 a configuration error.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import uuid
from collections.abc import Callable

import httpx

from ..db import open_engine
from ..settings import Settings
from . import config as cfgmod
from .errors import ConnectorConfigError, ConnectorError
from .graph.xlsx import parse_workbook
from .http import Call, RecordingTransport
from .refresh import PLAN_YEAR, graph_client, smartsheet_client
from .smartsheet.normalise import resolve_columns
from .successfactors import odata
from .successfactors.provider import SfSession
from .successfactors.web import SuccessFactorsAccess

CONNECTORS = ("successfactors", "smartsheet", "graph")
WIDTH = 152
TOKEN_PATH = re.compile(r"/oauth2?/(v2\.0/)?token$")


def _json(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return None


def count_sf(path: str, response: httpx.Response) -> int | None:
    if TOKEN_PATH.search(path):
        return None
    d = (_json(response) or {}).get("d")
    if isinstance(d, dict) and isinstance(d.get("results"), list):
        return len(d["results"])
    return 1 if d is not None else None


def count_smartsheet(path: str, response: httpx.Response) -> int | None:
    body = _json(response) or {}
    if path.endswith("/version"):
        return None
    if path.endswith("/columns"):
        return len(body.get("data", []))
    return len(body.get("rows", [])) if "rows" in body else None


def count_graph(path: str, response: httpx.Response) -> int | None:
    if TOKEN_PATH.search(path) or response.status_code != 200:
        return None
    body = _json(response)
    return 1 if isinstance(body, dict) else None  # site, driveItem: one each; downloads are counted by the step


class Recorder:
    def __init__(self, counter: Callable[[str, httpx.Response], int | None]) -> None:
        self.counter = counter
        self.transports: list[RecordingTransport] = []

    def wrap(self, transport: httpx.BaseTransport, name: str) -> httpx.BaseTransport:
        rec = RecordingTransport(transport, name, counter=self.counter)
        self.transports.append(rec)
        return rec

    def calls(self) -> list[Call]:
        return [c for t in self.transports for c in t.calls]


class Table:
    def __init__(self, out) -> None:
        self.out = out
        self.failures = 0

    def header(self) -> None:
        self.out.write(f"{'CONNECTOR':<15} {'MODE':<5} {'STEP':<26} {'METHOD':<6} {'ENDPOINT':<58} {'STATUS':>6} {'MS':>5} {'RECORDS':>7}  RESULT\n")
        self.out.write("-" * WIDTH + "\n")

    def line(self, connector: str, mode: str, step: str, method: str, endpoint: str, status: str, ms: str, records: str, result: str) -> None:
        # Long opaque ids (site, item, download token) are shortened for the screen.
        endpoint = re.sub(r"[^/:]{24,}", lambda m: m.group(0)[:10] + "…" if re.search(r"\d", m.group(0)) else m.group(0), endpoint)
        endpoint = endpoint if len(endpoint) <= 58 else endpoint[:55] + "..."
        step = step if len(step) <= 26 else step[:25] + "…"
        self.out.write(f"{connector:<15} {mode:<5} {step:<26} {method:<6} {endpoint:<58} {status:>6} {ms:>5} {records:>7}  {result}\n")


Step = tuple[str, Callable[[], object]]


def run_steps(table: Table, recorder: Recorder, connector: str, mode: str, steps: list[Step], token_label: str = "token") -> None:
    """Run each step and print one line per HTTP call it made. A step returns an int (records for
    its last call when the reply itself can't be counted), a short text result, "SKIP", or None."""
    for label, fn in steps:
        start = len(recorder.calls())
        try:
            result = fn()
            error = None
        except ConnectorError as e:
            result, error = None, f"FAIL {e.code}"
        except Exception as e:  # report and carry on: one failing endpoint shouldn't hide the rest
            result, error = None, f"FAIL {type(e).__name__}"
        calls = recorder.calls()[start:]
        if result == "SKIP":
            method, path = label.split(" ", 1)
            table.line(connector, mode, "write", method, path, "-", "-", "-", "SKIP (write, never pinged)")
            continue
        if not calls:
            table.line(connector, mode, label, "-", "-", "-", "-", "-", error or "SKIP (nothing to call)")
            table.failures += bool(error)
            continue
        # Pages are repeat calls to one path: number those. A redirect's target keeps the step's name.
        paged = [c for c in calls if not TOKEN_PATH.search(c.path)]
        n = sum(1 for c in paged if c.path == paged[0].path) if paged else 0
        i = 0
        for c in calls:
            is_token = bool(TOKEN_PATH.search(c.path))
            if is_token:
                step = token_label
            elif n > 1 and c.path == paged[0].path:
                i += 1
                step = f"{label} p{i}/{n}"
            else:
                step = label
            last = c is calls[-1]
            records = c.records
            if records is None and last and not is_token and isinstance(result, int) and not isinstance(result, bool):
                records = result
            ok = c.status is not None and c.status < 400
            verdict = (error or "OK") if last else ("OK (redirect)" if c.status in (301, 302, 303, 307, 308) else "OK" if ok else f"FAIL {c.status}")
            if last and not error and isinstance(result, str):
                verdict = f"OK ({result})"
            status = str(c.status) if c.status is not None else (c.error or "-")
            table.line(connector, mode, step, c.method, c.path, status, f"{c.ms:.0f}", "-" if records is None else str(records), verdict)
        table.failures += bool(error)


def ping_successfactors(table: Table, cfg: cfgmod.SfConfig, as_user: str | None, manager: str | None) -> None:
    mode = cfg.mode.upper()
    if cfg.live and not as_user:
        table.line("successfactors", mode, "setup", "-", "(needs --as <userId>: live reads act as a real person)", "-", "-", "-", "FAIL no-user")
        table.failures += 1
        return
    user = as_user or "noor"
    lead = manager or (user if cfg.live else "ken")
    bad = next((u for u in (user, lead) if not odata.USER_ID.match(u)), None)
    if bad is not None:
        table.line("successfactors", mode, "setup", "-", "(--as / --manager isn't a SuccessFactors userId)", "-", "-", "-", "FAIL bad-user-id")
        table.failures += 1
        return
    rec = Recorder(count_sf)
    try:
        # Live: count Goal_ calls in the app's database, with the running web app's (one budget).
        engine = open_engine(Settings().db_url, auto_migrate=Settings().auto_migrate) if cfg.live and cfg.goal_budget_per_min else None
        acc = SuccessFactorsAccess(cfg, current_year=PLAN_YEAR, wrap=rec.wrap, page_size=5, engine=engine)
    except Exception as e:  # e.g. unreadable key files: report, don't traceback
        code = e.code if isinstance(e, ConnectorError) else type(e).__name__
        table.line("successfactors", mode, "setup", "-", "-", "-", "-", "-", f"FAIL {code}")
        table.failures += 1
        return
    try:
        client = acc.client(user, SfSession(user, f"ping-{uuid.uuid4().hex}", time.time() + 3600))  # the only identity this ping acts as
        state: dict = {}

        def plans() -> int:
            state["plans"] = client.plans()
            return len(state["plans"])

        def default_plan() -> int:
            state["plan"] = client.default_plan_id()
            return 1

        def goals() -> int:
            plan = state.get("plan") or (state["plans"][0].id if state.get("plans") else None)
            if plan is None:
                return 0
            state["goals"] = client.goals(plan, user)
            return len(state["goals"])

        def one_goal() -> int | None:
            g = state["goals"][0] if state.get("goals") else None
            if g is None:
                return None
            return 1 if client.goal(g.plan_id, g.id) else 0

        steps: list[Step] = [
            ("plan templates", plans),
            ("default plan", default_plan),
            ("goals", goals),
            ("one goal", one_goal),
            ("user", lambda: 1 if client.user(user) else 0),
            ("manager chain", lambda: len(client.manager_chain(user, depth=3))),
            (f"direct reports ({lead})" if lead != user else "direct reports", lambda: len(client.direct_reports(lead))),
            ("POST /odata/v2/Goal_{planId}", lambda: "SKIP"),
        ]
        run_steps(table, rec, "successfactors", mode, steps, token_label=f"token ({user})")
    finally:
        acc.close()
        if engine is not None:
            engine.dispose()


def ping_smartsheet(table: Table, cfg: cfgmod.SmartsheetConfig) -> None:
    rec = Recorder(count_smartsheet)
    mode = cfg.mode.upper()
    try:
        client, _ = smartsheet_client(cfg, rec.wrap, page_size=5)
    except Exception as e:
        table.line("smartsheet", mode, "setup", "-", "-", "-", "-", "-", f"FAIL {type(e).__name__}")
        table.failures += 1
        return
    state: dict = {}

    def version() -> None:
        state["version"] = client.version(cfg.sheet_id)

    def columns() -> None:
        state["columns"] = client.columns_of(cfg.sheet_id)

    def rows() -> None:
        ids = resolve_columns(state["columns"], client.columns)
        client.rows(cfg.sheet_id, list(ids.values()))

    def unchanged() -> str:
        # Against the version just read: an unchanged sheet costs one version call and nothing else.
        same = client.fetch_enterprise_plan(cfg.sheet_id, PLAN_YEAR, last_version=state["version"]) is None
        return "unchanged, rows not read" if same else "changed since the check"

    try:
        run_steps(table, rec, "smartsheet", mode, [("version", version), ("columns", columns), ("rows", rows), ("version check", unchanged)])
    finally:
        client.http.close()


def ping_graph(table: Table, cfg: cfgmod.GraphConfig) -> None:
    rec = Recorder(count_graph)
    mode = cfg.mode.upper()
    try:
        client, _ = graph_client(cfg, rec.wrap)
    except Exception as e:
        code = e.code if isinstance(e, ConnectorError) else type(e).__name__
        table.line("graph", mode, "setup", "-", "-", "-", "-", "-", f"FAIL {code}")
        table.failures += 1
        return
    state: dict = {}

    def token() -> None:
        client.token()

    def site() -> None:
        state["site"] = client.site_id(cfg.site_host, cfg.site_path)

    def item() -> None:
        state["item"] = client.item(state["site"], cfg.item_path)

    def content() -> int:
        meta = state["item"]
        data = client.content(state["site"], meta["id"])
        assert data is not None
        goals, _ = parse_workbook(
            data, client.columns, sheet_name=cfg.sheet_name, plan_year=PLAN_YEAR, item_id=meta["id"],
            source_url=meta.get("webUrl", ""), source_modified=meta.get("lastModifiedDateTime"),
        )
        return len(goals)

    def unchanged() -> str:
        data = client.content(state["site"], state["item"]["id"], if_none_match=state["item"].get("eTag"))
        return "unchanged, not downloaded" if data is None else "changed"

    try:
        run_steps(table, rec, "graph", mode, [("token", token), ("site", site), ("drive item", item), ("download", content), ("etag check", unchanged)])
    finally:
        client.http.close()


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="Ping every connector endpoint (mock by default).")
    parser.add_argument("--only", choices=CONNECTORS)
    parser.add_argument("--as", dest="as_user", help="SuccessFactors userId to act as (required when SuccessFactors is live)")
    parser.add_argument("--manager", help="SuccessFactors userId whose direct reports to list, read as the --as person")
    args = parser.parse_args(argv)
    which = [args.only] if args.only else list(CONNECTORS)
    loaders = {"successfactors": cfgmod.load_sf, "smartsheet": cfgmod.load_smartsheet, "graph": cfgmod.load_graph}
    try:
        configs = {name: loaders[name](os.environ) for name in which}  # only what's pinged is read
    except ConnectorConfigError as e:
        out.write(f"ping: {e}\n")
        return 2
    table = Table(out)
    table.header()
    if "successfactors" in configs:
        ping_successfactors(table, configs["successfactors"], args.as_user, args.manager)  # type: ignore[arg-type]
    if "smartsheet" in configs:
        ping_smartsheet(table, configs["smartsheet"])  # type: ignore[arg-type]
    if "graph" in configs:
        ping_graph(table, configs["graph"])  # type: ignore[arg-type]
    out.write("-" * WIDTH + "\n")
    summary = ", ".join(f"{n} {configs[n].mode}" for n in which)
    out.write(f"{'all endpoints answered' if not table.failures else f'{table.failures} step(s) failed'} ({summary})\n")
    return 0 if not table.failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
