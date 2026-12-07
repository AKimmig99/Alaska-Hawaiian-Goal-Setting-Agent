"""The Smartsheet and Graph clients and the refresh job, run against their fakes (no network)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.connectors import config as cfgmod
from app.connectors.errors import RateLimited, SchemaError
from app.connectors.graph.xlsx import excel_date
from app.connectors.refresh import graph_client, refresh, smartsheet_client
from app.connectors.snapshot import SnapshotStore
from conftest import migrated_engine


_STORES: dict = {}


def store_of(tmp_path) -> SnapshotStore:
    """One snapshot store (a migrated SQLite database) per test."""
    if tmp_path not in _STORES:
        _STORES[tmp_path] = SnapshotStore(migrated_engine(f"sqlite:///{tmp_path}/snapshots.db"))
    return _STORES[tmp_path]


def raw(tmp_path, name):
    """The stored snapshot text, as the database holds it."""
    from sqlalchemy import select

    from app.db import connector_snapshot

    with store_of(tmp_path).engine.connect() as conn:
        return conn.execute(select(connector_snapshot.c.payload).where(connector_snapshot.c.name == name)).scalar_one()


def cfg(tmp_path):
    return cfgmod.load_refresh({})


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def wrap(self, transport, name):
        outer = self

        class T(httpx.BaseTransport):
            def handle_request(self, request):
                outer.requests.append(request)
                return transport.handle_request(request)

        return T()


# -- Smartsheet ------------------------------------------------------------------------------------

def test_smartsheet_reads_only_mapped_columns_and_stops_on_total_row_count(tmp_path):
    rec = Recorder()
    c = cfg(tmp_path)
    client, fake = smartsheet_client(c.smartsheet, rec.wrap, page_size=5)
    plan = client.fetch_enterprise_plan(c.smartsheet.sheet_id, 2027)
    assert plan is not None
    rows = [r for r in rec.requests if r.url.path.endswith(f"/sheets/{c.smartsheet.sheet_id}")]
    total = len(fake.sheet["rows"])
    assert len(rows) == -(-total // 5)  # one request per page, never a page past the last
    owner = next(col["id"] for col in fake.columns["data"] if col["type"] == "CONTACT_LIST")
    for r in rows:
        assert str(owner) not in r.url.params["columnIds"].split(",")
    assert all(r.headers["Authorization"].startswith("Bearer ") for r in rec.requests)
    refs = [o.ref for o in plan.outcomes]
    assert refs == ["EO-01", "EO-02", "EO-03"]
    divisions = {i.owning_division for o in plan.outcomes for i in o.initiatives}
    assert divisions == {"Commercial", "Technology"}
    assert len(plan.rejected) == 1 and plan.rejected[0].reason.startswith("formula error")
    assert plan.provenance.mock is True


def test_smartsheet_snapshot_never_carries_contact_values(tmp_path):
    c = cfg(tmp_path)
    assert refresh(c, store_of(tmp_path), ["smartsheet"]) == {"smartsheet": "updated"}
    text = raw(tmp_path, "smartsheet")
    _, fake = smartsheet_client(c.smartsheet)
    for row in fake.sheet["rows"]:
        for cell in row["cells"]:
            v = cell.get("value")
            if isinstance(v, str) and "@" in v:
                assert v not in text
    assert refresh(c, store_of(tmp_path), ["smartsheet"]) == {"smartsheet": "unchanged"}  # GET /sheets/{id}/version


def test_a_missing_column_title_is_a_schema_error_not_a_dropped_field(tmp_path):
    c = cfg(tmp_path)
    client, _ = smartsheet_client(c.smartsheet)
    client.columns = {**client.columns, "item": "No Such Column"}
    with pytest.raises(SchemaError):
        client.fetch_enterprise_plan(c.smartsheet.sheet_id, 2027)


def test_smartsheet_rate_limit_waits_at_least_a_minute(tmp_path):
    c = cfg(tmp_path)
    client, fake = smartsheet_client(c.smartsheet)
    sleeps: list[float] = []
    client.sleep = sleeps.append
    fake.inject("/columns", httpx.Response(429, json={"errorCode": 4003, "message": "Rate limit exceeded.", "refId": "x"}))
    assert client.columns_of(c.smartsheet.sheet_id)
    assert sleeps == [60.0]
    client.attempts = 1
    fake.inject("/columns", httpx.Response(429, json={"errorCode": 4003, "message": "Rate limit exceeded.", "refId": "x"}))
    with pytest.raises(RateLimited):
        client.columns_of(c.smartsheet.sheet_id)


def test_a_failed_refresh_keeps_the_last_good_snapshot(tmp_path):
    c = cfg(tmp_path)
    refresh(c, store_of(tmp_path), ["smartsheet"])
    before = raw(tmp_path, "smartsheet")

    def broken(transport, name):
        return httpx.MockTransport(lambda r: httpx.Response(404, json={"errorCode": 1006, "message": "Not Found.", "refId": "x"}))

    out = refresh(c, store_of(tmp_path), ["smartsheet"], wrap=broken)
    assert out["smartsheet"].startswith("failed")
    assert raw(tmp_path, "smartsheet") == before


# -- Graph -----------------------------------------------------------------------------------------

def test_graph_downloads_through_the_302_without_sending_the_token(tmp_path):
    rec = Recorder()
    c = cfg(tmp_path)
    client, _ = graph_client(c.graph, rec.wrap)
    g = c.graph
    snap = client.fetch_snapshot(site_host=g.site_host, site_path=g.site_path, item_path=g.item_path, sheet_name=g.sheet_name, plan_year=2027)
    assert snap is not None
    token = [r for r in rec.requests if r.url.path.endswith("/oauth2/v2.0/token")]
    assert len(token) == 1
    form = httpx.QueryParams(token[0].content.decode())
    assert form["grant_type"] == "client_credentials" and form["scope"] == "https://graph.microsoft.com/.default"
    download = [r for r in rec.requests if r.url.host.startswith("download.")]
    assert len(download) == 1 and "Authorization" not in download[0].headers
    assert {x.level for x in snap.goals} == {"division", "team"}
    assert snap.provenance.mock is True


def test_graph_unchanged_file_answers_304(tmp_path):
    c = cfg(tmp_path)
    assert refresh(c, store_of(tmp_path), ["graph"]) == {"graph": "updated"}
    assert refresh(c, store_of(tmp_path), ["graph"]) == {"graph": "unchanged"}
    snap = store_of(tmp_path).read("graph")
    assert snap["mode"] == "mock" and snap["provenance"]["mock"] is True


def test_graph_snapshot_keeps_mapped_columns_only(tmp_path):
    c = cfg(tmp_path)
    refresh(c, store_of(tmp_path), ["graph"])
    snap = json.loads(raw(tmp_path, "graph"))
    keys = {k for g in snap["goals"] for k in g}
    assert not keys & {"owner", "email", "name", "rating", "score"}


def test_excel_dates_arrive_as_serials_or_dates():
    assert excel_date(46296) == "2026-10-01"
    assert excel_date("2026-10-01") == "2026-10-01"
    assert excel_date("") is None and excel_date("soon") is None


# -- contact data never travels further than the HTTP reply ----------------------------------------

def test_no_contact_cell_or_option_reaches_the_normaliser_or_the_snapshot(tmp_path, monkeypatch):
    import app.connectors.smartsheet.client as sc

    c = cfg(tmp_path)
    seen: list = []
    real_records = sc.records

    def spy(rows, column_ids):
        seen.append((rows, column_ids))
        return real_records(rows, column_ids)

    monkeypatch.setattr(sc, "records", spy)
    rec = Recorder()
    client, fake = smartsheet_client(c.smartsheet, rec.wrap)
    owner = next(col for col in fake.columns["data"] if col["type"] == "CONTACT_LIST")
    assert owner["contactOptions"]  # the fake does send them, like the real API
    cols = client.columns_of(c.smartsheet.sheet_id)
    assert all("contactOptions" not in col for col in cols)
    assert {k for col in cols for k in col} <= {"id", "index", "title", "type", "primary"}
    client.fetch_enterprise_plan(c.smartsheet.sheet_id, 2027)
    (rows, column_ids), = seen
    assert owner["id"] not in column_ids.values()
    assert all(cell["columnId"] != owner["id"] for row in rows for cell in row["cells"])
    refresh(c, store_of(tmp_path), ["smartsheet"])
    text = raw(tmp_path, "smartsheet")
    assert "owner@example.invalid" not in text and "Invented Owner" not in text and "contactOptions" not in text


def test_a_changed_sheet_is_read_again_without_ever_asking_for_unmapped_columns(tmp_path):
    rec = Recorder()
    c = cfg(tmp_path)
    client, fake = smartsheet_client(c.smartsheet, rec.wrap)
    v = client.version(c.smartsheet.sheet_id)
    assert v == str(fake.sheet["version"])
    assert client.fetch_enterprise_plan(c.smartsheet.sheet_id, 2027, last_version=v) is None
    fake.sheet["version"] += 1  # someone edited the sheet
    assert client.fetch_enterprise_plan(c.smartsheet.sheet_id, 2027, last_version=v) is not None
    sheet_reads = [r for r in rec.requests if r.url.path.endswith(f"/sheets/{c.smartsheet.sheet_id}")]
    assert sheet_reads and all("columnIds" in r.url.params for r in sheet_reads)
    assert not any("ifVersionAfter" in r.url.params for r in rec.requests)


def test_only_smartsheets_documented_formula_errors_reject_a_row():
    from app.connectors.smartsheet.normalise import is_formula_error

    for token in ("#UNPARSEABLE", "#CIRCULAR REFERENCE", "#INVALID REF", "#DIVIDE BY ZERO", "#NO MATCH", "#REF", " #invalid data type "):
        assert is_formula_error(token), token
    for text in ("#1 priority for the hubs", "#hashtag", "Ref #12", None, 3):
        assert not is_formula_error(text), text


# -- the refresh job -------------------------------------------------------------------------------

def test_any_failure_is_recorded_per_connector_and_the_other_still_runs(tmp_path, monkeypatch):
    import app.connectors.refresh as job

    def boom(*a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(job, "smartsheet_client", boom)
    assert refresh(cfg(tmp_path), store_of(tmp_path)) == {"smartsheet": "failed: RuntimeError", "graph": "updated"}


def test_a_snapshot_from_the_other_mode_is_ignored(tmp_path):
    c = cfg(tmp_path)
    refresh(c, store_of(tmp_path), ["smartsheet"])
    store = store_of(tmp_path)
    snap = store.read("smartsheet")
    snap["mode"] = "live"  # as if a live job had written it
    store.write("smartsheet", snap)
    assert refresh(c, store_of(tmp_path), ["smartsheet"]) == {"smartsheet": "updated"}  # not "unchanged" on a live version
    assert store.read("smartsheet")["mode"] == "mock"


def test_the_job_reads_only_the_connectors_it_refreshes(tmp_path):
    env = {"GRAPH_MODE": "live"}  # incomplete Graph config
    c = cfgmod.load_refresh(env, names=["smartsheet"])
    assert c.graph is None and refresh(c, store_of(tmp_path), ["smartsheet"]) == {"smartsheet": "updated"}
    with pytest.raises(cfgmod.ConnectorConfigError):
        cfgmod.load_refresh(env)
