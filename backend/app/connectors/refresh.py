"""The refresh job: reads Smartsheet (enterprise goals) and Graph (team goals) and writes snapshots.

    python -m app.connectors.refresh [smartsheet|graph|all]

Job-called, with nobody signed in (DR26). It holds only the Smartsheet token and the Graph
credential (RefreshConfig) and never imports the SuccessFactors connector: a job has no person to
act as, so it can't read SuccessFactors at all (CON18). On failure the last good snapshot stays and
the status shows it as stale. Logs say what ran and whether it worked; never tokens or cell values.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable

import httpx

from .con18 import Con18Violation, startup_check_cron
from .config import GraphConfig, RefreshConfig, SmartsheetConfig, load_refresh
from .errors import ConnectorConfigError, ConnectorError
from .graph.client import GraphClient
from .graph.fake import FakeGraph
from .http import live_transport, make_client
from .smartsheet.client import SmartsheetClient
from .smartsheet.fake import FakeSmartsheet
from ..db import open_engine
from ..settings import Settings
from .snapshot import SnapshotStore, now_iso

log = logging.getLogger("goal_coach.connectors.refresh")
Wrap = Callable[[httpx.BaseTransport, str], httpx.BaseTransport]
NAMES = ("smartsheet", "graph")
PLAN_YEAR = 2027  # the plan year the grounding is for; kept in step with coach.reference.PLAN_YEAR by a test


def smartsheet_client(c: SmartsheetConfig, wrap: Wrap | None = None, page_size: int = 100) -> tuple[SmartsheetClient, FakeSmartsheet | None]:
    fake = None if c.live else FakeSmartsheet(access_token=c.access_token)
    transport = live_transport(c.mode) if c.live else httpx.MockTransport(fake)  # type: ignore[arg-type]
    if wrap is not None:
        transport = wrap(transport, "smartsheet")
    http = make_client(transport, c.api_base_url, c.timeout_s)
    return SmartsheetClient(http, c.access_token, columns=c.columns, page_size=page_size, mock=not c.live), fake


def graph_client(c: GraphConfig, wrap: Wrap | None = None) -> tuple[GraphClient, FakeGraph | None]:
    fake = None
    if c.live:
        transport: httpx.BaseTransport = live_transport(c.mode)
        cert = None
        if c.cert_path and c.key_path:
            try:
                cert = (c.key_path.read_bytes(), c.cert_path.read_bytes())
            except OSError as e:
                raise ConnectorConfigError("Microsoft Graph is set to live but GRAPH_CLIENT_CERT_PATH or GRAPH_CLIENT_KEY_PATH can't be read.") from e
    else:
        fake = FakeGraph(graph_base_url=c.api_base_url, login_base_url=c.login_base_url, tenant_id=c.tenant_id, client_id=c.client_id, client_secret=c.client_secret or "")
        transport = httpx.MockTransport(fake)
        cert = None
    if wrap is not None:
        transport = wrap(transport, "graph")
    http = make_client(transport, c.api_base_url, c.timeout_s)
    client = GraphClient(
        http, login_base_url=c.login_base_url, tenant_id=c.tenant_id, client_id=c.client_id,
        client_secret=c.client_secret, cert=cert, columns=c.columns, mock=not c.live,
    )
    return client, fake


def refresh(cfg: RefreshConfig, store: SnapshotStore, names: list[str] | tuple[str, ...] = NAMES, wrap: Wrap | None = None) -> dict[str, str]:
    """Refresh the named snapshots. Returns name -> "updated" | "unchanged" | "failed: <code>".

    A failure of any kind leaves the last good snapshot in place and is recorded per connector, so
    one broken source never stops the other. A prior snapshot written in a different mode (mock vs
    live) is ignored: its version says nothing about the source now configured."""
    results: dict[str, str] = {}
    for name in names:
        c = cfg.smartsheet if name == "smartsheet" else cfg.graph if name == "graph" else None
        if c is None:
            results[name] = "failed: not-configured"
            continue
        prior = store.read(name)
        if prior is not None and prior.get("mode") != c.mode:
            prior = None
        last = (prior or {}).get("provenance", {}).get("sourceVersion") if prior else None
        try:
            if name == "smartsheet":
                assert cfg.smartsheet is not None
                sclient, _ = smartsheet_client(cfg.smartsheet, wrap)
                try:
                    plan = sclient.fetch_enterprise_plan(cfg.smartsheet.sheet_id, PLAN_YEAR, last_version=last)
                finally:
                    sclient.http.close()
                payload = plan.to_json() if plan else None
            else:
                assert cfg.graph is not None
                g = cfg.graph
                gclient, _ = graph_client(g, wrap)
                try:
                    snap = gclient.fetch_snapshot(site_host=g.site_host, site_path=g.site_path, item_path=g.item_path, sheet_name=g.sheet_name, plan_year=PLAN_YEAR, last_etag=last)
                finally:
                    gclient.http.close()
                payload = snap.to_json() if snap else None
        except ConnectorError as e:
            log.warning("refresh %s failed: %s %s", name, e.http_status, e.code)
            results[name] = f"failed: {e.code}"
            continue
        except Exception as e:  # noqa: BLE001 - per connector; never let one source stop the other
            log.warning("refresh %s failed: %s", name, type(e).__name__)
            results[name] = f"failed: {type(e).__name__}"
            continue
        if payload is None and prior is not None:
            prior["refreshedAt"] = now_iso()
            store.write(name, prior)
            results[name] = "unchanged"
        elif payload is not None:
            store.write(name, {"source": name, "mode": c.mode, "refreshedAt": now_iso(), **payload})
            results[name] = "updated"
        log.info("refresh %s: %s", name, results[name])
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh the Smartsheet and Graph snapshots.")
    parser.add_argument("which", nargs="?", default="all", choices=["all", *NAMES])
    args = parser.parse_args(argv)
    names = list(NAMES) if args.which == "all" else [args.which]
    try:
        startup_check_cron()  # CON18: this job never holds SuccessFactors signing
    except Con18Violation as e:
        print(f"refresh: {e}", file=sys.stderr)
        return 2
    try:
        cfg = load_refresh(names=names)
    except ConnectorConfigError as e:
        print(f"refresh: {e}", file=sys.stderr)
        return 2
    settings = Settings()
    engine = open_engine(settings.db_url, auto_migrate=settings.auto_migrate)
    try:
        results = refresh(cfg, SnapshotStore(engine), names)
    finally:
        engine.dispose()
    for name, result in results.items():
        c = cfg.smartsheet if name == "smartsheet" else cfg.graph
        mode = c.mode.upper() if c else "-"
        print(f"{name:<11} {mode:<5} {result}  -> connector_snapshot")
    return 0 if all(not r.startswith("failed") for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
