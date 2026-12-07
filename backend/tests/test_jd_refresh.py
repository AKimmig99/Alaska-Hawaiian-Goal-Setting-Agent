"""The refresh job end to end against the fake library with the real JD fixtures. Offline."""

from __future__ import annotations

import io
import logging

import httpx
import pytest

from app.connectors import con18
from app.connectors.graph.fake_library import FakeLibrary
from conftest import migrated_engine
from app.jobs import refresh_content
from app.jobs.refresh_content import run
from app.rolecontext.jd_fixtures import JD_FIXTURES, LEAK
from app.rolecontext.store import RoleContextRepo
from app.rolecontext.titles import normalise_title, title_from_filename

N_FILES = len(JD_FIXTURES)  # 19
AMBIGUOUS_ROWS = {"program manager", "senior analyst"}
N_ROWS = N_FILES - len(AMBIGUOUS_ROWS)  # one row per title: each ambiguous pair is ONE row


@pytest.fixture(autouse=True)
def _con18_flag(monkeypatch):
    # run() marks the process as a cron process (CON18); never leak that into other tests.
    monkeypatch.setattr(con18, "_cron", False)


class Rec(httpx.BaseTransport):
    def __init__(self, inner):
        self.inner, self.handler, self.seen = inner, inner.handler, []

    def handle_request(self, request):
        self.seen.append((request.url.host, request.url.path))
        return self.inner.handle_request(request)


class Job:
    def __init__(self, tmp_path, lib=None):
        self.lib = lib or FakeLibrary()
        self.url = f"sqlite:///{tmp_path}/jd.db"
        self.engine = migrated_engine(self.url)
        self.repo = RoleContextRepo(self.engine)
        self.recs: list[Rec] = []
        self.out = self.err = ""
        self.tick = 0

    def _wrap(self, transport, _name):
        self.recs.append(Rec(transport))
        return self.recs[-1]

    def go(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        self.tick += 1
        from datetime import datetime, timezone

        code = run(
            list(argv) or ["--fake"], {"GOAL_COACH_DB_URL": self.url, **(env or {})}, out=out, err=err, modules=(),
            fake_library=self.lib, wrap=self._wrap, engine=self.engine, now=lambda: datetime(2026, 12, 1, 8, self.tick, tzinfo=timezone.utc),
        )
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def fault(self, needle, response, times=1):
        self.recs[-1].handler.inject(needle, response, times)

    def rows(self):
        return {r.normalised_title: r for r in self.repo.all()}


def key(filename):
    return normalise_title(title_from_filename(filename))


def test_first_run_stores_every_fixture_with_its_expected_status_and_reason(tmp_path):
    job = Job(tmp_path)
    assert job.go() == 0
    rows = job.rows()
    assert len(rows) == N_ROWS
    for f in JD_FIXTURES:
        row = rows[key(f.filename)]
        assert (row.status, row.reason) == (f.expect_status, f.expect_reason), f.filename
        if f.expect_status != "ambiguous":
            assert row.display_title == title_from_filename(f.filename)
            assert row.source_modified and row.fetched_at == "2026-12-01T08:01:00Z"
            assert row.source_item_id == job.lib.item_id(f.filename)
        else:
            assert row.sections == {}
    ok = rows["data engineer"]
    assert set(ok.sections) <= {"summary", "responsibilities", "skills"} and ok.sections
    assert f"add={N_ROWS - 2}" in job.out
    assert "skipped: folder=1 not_docx=1" in job.out
    assert "ambiguous=2" in job.out and "failed=0" in job.out
    assert job.lib.count("content") == N_FILES - 4  # the four ambiguous files are never downloaded


def test_a_second_run_downloads_nothing_and_changes_nothing_but_the_check_time(tmp_path):
    job = Job(tmp_path)
    job.go()
    before = job.rows()
    content_before = job.lib.count("content")
    assert job.go() == 0
    assert job.lib.count("content") == content_before and job.lib.count("download") == content_before
    assert "add=0" in job.out and f"unchanged={N_ROWS - 2}" in job.out and "update=0" in job.out
    after = job.rows()
    assert set(after) == set(before)
    for k, row in after.items():
        same = {f: getattr(row, f) for f in ("display_title", "source_item_id", "source_etag", "status", "reason", "sections")}
        assert same == {f: getattr(before[k], f) for f in same}
        if row.status != "ambiguous":
            assert row.fetched_at == "2026-12-01T08:02:00Z"  # "last checked" moves


def test_a_new_etag_downloads_only_that_file(tmp_path):
    job = Job(tmp_path)
    job.go()
    job.lib.replace("Data Engineer.docx", job.lib._entries["Data Engineer.docx"].data)  # same bytes, new eTag
    n = job.lib.count("content")
    assert job.go() == 0
    assert job.lib.count("content") == n + 1
    assert "update=1" in job.out and "Data Engineer -> update [ok]" in job.out


def test_changed_content_changes_the_stored_row(tmp_path):
    job = Job(tmp_path)
    job.go()
    other = next(f for f in JD_FIXTURES if f.filename == "Fleet Planner.docx").data
    job.lib.replace("Data Engineer.docx", other)
    job.go()
    assert job.rows()["data engineer"].sections == job.rows()["fleet planner"].sections


def test_a_file_that_left_the_library_is_pruned(tmp_path):
    job = Job(tmp_path)
    job.go()
    job.lib.remove("Fleet Planner.docx")
    assert job.go() == 0
    rows = job.rows()
    assert "fleet planner" not in rows and len(rows) == N_ROWS - 1
    assert "remove=1" in job.out and "Fleet Planner -> remove [ok]" in job.out


def test_an_empty_listing_prunes_nothing_and_exits_2(tmp_path):
    job = Job(tmp_path)
    job.go()
    before = job.rows()
    job.lib = FakeLibrary([])  # only a folder and a pdf are left
    assert job.go() == 2
    assert job.rows() == before
    assert "no .docx files" in job.err


def test_a_listing_failure_prunes_nothing_and_exits_2(tmp_path):
    job = Job(tmp_path)
    job.go()
    before = job.rows()
    original = refresh_content.build_library

    def faulty(cfg, **kw):
        library, http = original(cfg, **kw)
        job.recs[-1].handler.inject("/children", httpx.Response(403, json={"error": {"code": "accessDenied", "message": "x"}}))
        return library, http

    refresh_content.build_library = faulty
    try:
        assert job.go() == 2
    finally:
        refresh_content.build_library = original
    assert job.rows() == before and "accessDenied" in job.err


def test_a_failing_download_does_not_stop_the_others(tmp_path):
    job = Job(tmp_path)
    original = refresh_content.build_library

    def faulty(cfg, **kw):
        library, http = original(cfg, **kw)
        job.recs[-1].handler.inject(f"/items/{job.lib.item_id('Data Engineer.docx')}/content", httpx.Response(404, json={"error": {"code": "itemNotFound", "message": "x"}}), times=3)
        return library, http

    refresh_content.build_library = faulty
    try:
        assert job.go() == 2
    finally:
        refresh_content.build_library = original
    rows = job.rows()
    assert "data engineer" not in rows and len(rows) == N_ROWS - 1
    assert "Data Engineer -> failed" in job.out and "failed=1" in job.out
    assert job.go() == 0  # nothing is wedged: the next run adds it
    assert "data engineer" in job.rows()


def test_a_failed_download_keeps_the_previous_row(tmp_path):
    job = Job(tmp_path)
    job.go()
    before = job.rows()["data engineer"]
    job.lib.touch("Data Engineer.docx")
    original = refresh_content.build_library

    def faulty(cfg, **kw):
        library, http = original(cfg, **kw)
        job.recs[-1].handler.inject("/content", httpx.Response(404, json={"error": {"code": "itemNotFound"}}), times=3)
        return library, http

    refresh_content.build_library = faulty
    try:
        assert job.go() == 2
    finally:
        refresh_content.build_library = original
    assert job.rows()["data engineer"].source_etag == before.source_etag


def test_the_cleaner_failing_unexpectedly_is_stored_as_unreadable(tmp_path, monkeypatch):
    job = Job(tmp_path, FakeLibrary([("Data Engineer.docx", b"x")]))
    monkeypatch.setattr(refresh_content, "clean_docx", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom with content")))
    assert job.go() == 0
    row = job.rows()["data engineer"]
    assert (row.status, row.reason, row.sections) == ("rejected", "unreadable", {})
    assert "boom" not in job.out + job.err


def test_two_files_one_title_make_one_ambiguous_row_and_no_download(tmp_path):
    job = Job(tmp_path)
    job.go()
    rows = job.rows()
    for k in AMBIGUOUS_ROWS:
        assert (rows[k].status, rows[k].reason, rows[k].sections) == ("ambiguous", "duplicate_title", {})
    pairs = {job.lib.item_id(n) for n in ("Program Manager.docx", "Program-Manager.docx")}
    assert set(rows["program manager"].source_item_id.split(",")) == pairs
    assert job.out.count("-> ambiguous") == 2


def test_removing_one_of_a_pair_lets_the_other_become_a_normal_row(tmp_path):
    job = Job(tmp_path)
    job.go()
    job.lib.remove("Program-Manager.docx")
    assert job.go() == 0
    row = job.rows()["program manager"]
    assert row.status != "ambiguous" and row.display_title == "Program Manager"


def test_dry_run_changes_nothing_and_says_what_would_change(tmp_path):
    job = Job(tmp_path)
    job.go()
    before = job.rows()
    job.lib.touch("Data Engineer.docx")
    job.lib.remove("Fleet Planner.docx")
    job.lib.add("Brand New Role.docx", next(f for f in JD_FIXTURES if f.filename == "Fleet Planner.docx").data)
    assert job.go("--fake", "--dry-run") == 0
    assert job.rows() == before
    assert "DRY RUN" in job.out
    for line in ("Data Engineer -> update [ok]", "Fleet Planner -> remove [ok]", "Brand New Role -> add [ok]", "Crew Scheduler -> unchanged [ok]", "Network Planner -> unchanged [rejected/salary]"):
        assert line in job.out


def test_dry_run_creates_no_database_and_reports_everything_as_new(tmp_path):
    out, err = io.StringIO(), io.StringIO()
    url = f"sqlite:///{tmp_path}/never.db"
    code = run(["--fake", "--dry-run"], {"GOAL_COACH_DB_URL": url}, out=out, err=err, modules=())
    assert code == 0 and not (tmp_path / "never.db").exists()
    assert out.getvalue().count("-> add") == N_ROWS - 2 and "-> ambiguous" in out.getvalue()


def test_dry_run_against_a_database_without_the_table_creates_nothing(tmp_path):
    import sqlite3

    path = tmp_path / "other.db"
    sqlite3.connect(path).execute("create table x (a)").connection.commit()
    code = run(["--fake", "--dry-run"], {"GOAL_COACH_DB_URL": f"sqlite:///{path}"}, out=io.StringIO(), err=io.StringIO(), modules=())
    assert code == 0
    tables = {r[0] for r in sqlite3.connect(path).execute("select name from sqlite_master where type='table'")}
    assert tables == {"x"}


def test_fake_ignores_a_live_environment(tmp_path):
    job = Job(tmp_path)
    assert job.go("--fake", env={"JD_MODE": "live", "JD_TENANT_ID": "tenant-canary"}) == 0
    assert "mock library" in job.out and "tenant-canary" not in job.out + job.err


def test_live_without_its_variables_fails_closed_naming_them_and_exits_1(tmp_path):
    job = Job(tmp_path)
    assert job.go("--dry-run", env={"JD_MODE": "live", "JD_CLIENT_ID": "client-canary-value"}) == 1
    for name in ("JD_TENANT_ID", "JD_CLIENT_CERT_PATH", "JD_CLIENT_KEY_PATH", "JD_LIBRARY_NAME", "JD_SITE_HOST", "JD_SITE_PATH"):
        assert name in job.err
    assert "JD_CLIENT_ID" not in job.err and "client-canary-value" not in job.err + job.out
    assert not job.recs  # no transport was built, nothing was called


def test_a_bad_mode_is_a_config_error(tmp_path):
    job = Job(tmp_path)
    assert job.go("--dry-run", env={"JD_MODE": "maybe"}) == 1 and "JD_MODE" in job.err


def test_the_job_refuses_to_start_with_a_successfactors_credential_and_calls_nothing(tmp_path):
    job = Job(tmp_path)
    for var in ("SF_KEYVAULT_KEY_ID", "SF_IAS_PRIVATE_KEY_PATH"):
        assert job.go(env={var: "kv-canary"}) == 1
        assert var in job.err and "kv-canary" not in job.err
    assert not job.recs and job.rows() == {}


def test_the_job_refuses_when_successfactors_code_is_loaded():
    code = run(["--fake", "--dry-run"], {}, out=io.StringIO(), err=io.StringIO(), modules=["app.connectors.successfactors.client"])
    assert code == 1


def test_nothing_from_the_files_reaches_the_output_or_the_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    job = Job(tmp_path)
    job.go()
    job.go("--fake", "--dry-run")
    job.lib.remove("Fleet Planner.docx")
    job.go()
    canaries = [t for texts in LEAK.values() for t in texts]
    for row in job.rows().values():
        canaries += list(row.sections.values())
        canaries += [line for text in row.sections.values() for line in text.splitlines() if len(line) > 12]
    assert len(canaries) > 20
    seen = job.out + job.err + "\n".join(r.getMessage() for r in caplog.records)
    for c in canaries:
        assert c not in seen
    for needle in ("mock-graph-", "Bearer", "download.mock.invalid/download/", "$", "£"):
        assert needle not in job.out + job.err
