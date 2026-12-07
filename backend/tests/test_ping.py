"""`npm run connectors:ping`: every endpoint answers in mock mode, nothing secret is printed."""

from __future__ import annotations

import io
import re

from app.connectors import ping
from app.connectors.successfactors.token import mock_signing_key
from sf_keys import live_sf_env

ROW = re.compile(r"^(successfactors|smartsheet|graph)\s")


def run(argv=None):
    out = io.StringIO()
    code = ping.main(argv or [], out)
    return code, out.getvalue()


def rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if ROW.match(line)]


def col(line: str, name: str, header: str) -> str:
    """A column's text, cut by the header's positions."""
    names = ["CONNECTOR", "MODE", "STEP", "METHOD", "ENDPOINT", "STATUS", "MS", "RECORDS", "RESULT"]
    starts = {n: header.index(n) for n in names}
    # Right-aligned columns end where the header word ends.
    bounds = {
        "STEP": (starts["STEP"], starts["METHOD"]),
        "METHOD": (starts["METHOD"], starts["ENDPOINT"]),
        "RECORDS": (starts["MS"] + 2, starts["RECORDS"] + len("RECORDS")),
        "RESULT": (starts["RESULT"], None),
    }
    a, b = bounds[name]
    return line[a:b].strip()


def test_every_endpoint_answers_in_mock_mode():
    code, text = run()
    assert code == 0, text
    header = text.splitlines()[0]
    assert header.split()[:3] == ["CONNECTOR", "MODE", "STEP"]
    lines = rows(text)
    assert {r.split()[0] for r in lines} == {"successfactors", "smartsheet", "graph"}
    for r in lines:
        assert r.split()[1] == "MOCK"
        assert re.search(r"\b(OK|OK \(.+\)|SKIP \(write, never pinged\))$", r.rstrip()), r
    steps = [col(r, "STEP", header) for r in lines]
    for want in ("token (noor)", "manager chain", "direct reports (ken) p1/3", "version", "columns", "rows p1/3", "version check", "etag check"):
        assert want in steps, want
    # Token calls and bare version checks carry no record count; Smartsheet pages count their rows.
    for r in lines:
        step = col(r, "STEP", header)
        if step.startswith("token") or step in ("version", "version check"):
            assert col(r, "RECORDS", header) == "-", r
    pages = [int(col(r, "RECORDS", header)) for r in lines if col(r, "STEP", header).startswith("rows p")]
    assert pages == [5, 5, 3]
    assert any("POST" in r and "SKIP" in r for r in lines)  # writes are listed, never sent
    assert text.rstrip().endswith("(successfactors mock, smartsheet mock, graph mock)")


def test_the_smartsheet_version_check_uses_the_version_endpoint_against_the_real_version():
    _, text = run(["--only", "smartsheet"])
    version_rows = [r for r in rows(text) if "/version" in r]
    assert len(version_rows) == 2 and version_rows[-1].rstrip().endswith("OK (unchanged, rows not read)")
    assert "999999999" not in text and "ifVersionAfter" not in text


def test_ping_prints_no_tokens_keys_or_goal_text():
    _, text = run()
    assert "Bearer" not in text and "access_token" not in text and "assertion" not in text.lower()
    assert "BEGIN" not in text and mock_signing_key().cert_pem.decode().splitlines()[1] not in text
    assert not re.search(r"mock-[0-9a-f]{32}|mock-graph-[0-9a-f]{32}", text)  # the fakes' issued tokens
    assert "mock-smartsheet-token" not in text and "mock-client-secret" not in text
    assert "guest" not in text.lower() and "pipeline" not in text.lower()  # no goal wording


def test_only_runs_and_validates_one_connector(monkeypatch):
    monkeypatch.setenv("SF_MODE", "live")  # incomplete: would be a config error if it were read
    monkeypatch.setenv("SMARTSHEET_MODE", "live")
    code, text = run(["--only", "graph"])
    assert code == 0 and {r.split()[0] for r in rows(text)} == {"graph"}


def test_manager_reports_are_read_as_the_as_person():
    code, text = run(["--only", "successfactors", "--as", "ken", "--manager", "noor"])
    header = text.splitlines()[0]
    tokens = [col(r, "STEP", header) for r in rows(text) if "/oauth/token" in r]
    assert code == 0 and tokens == ["token (ken)"]  # one person, one token
    assert any(col(r, "STEP", header) == "direct reports (noor)" for r in rows(text))


def test_a_bad_user_id_is_a_clean_failure_not_a_traceback():
    code, text = run(["--only", "successfactors", "--as", "bad user"])
    assert code == 1 and "FAIL bad-user-id" in text and "Traceback" not in text
    assert "/oauth/token" not in text  # nothing was sent


def _live_sf(monkeypatch, tmp_path):
    live_sf_env(monkeypatch, tmp_path)
    monkeypatch.setenv("GOAL_COACH_DB_URL", f"sqlite:///{tmp_path}/ping.db")


def test_live_successfactors_without_a_person_fails_clearly(monkeypatch, tmp_path):
    _live_sf(monkeypatch, tmp_path)
    code, text = run(["--only", "successfactors"])
    assert code == 1 and "FAIL no-user" in text and "LIVE" in text


def test_an_unreadable_live_certificate_fails_cleanly(monkeypatch, tmp_path):
    _live_sf(monkeypatch, tmp_path)
    monkeypatch.setenv("SF_SAML_CERT_PATH", str(tmp_path / "missing.pem"))
    code, text = run(["--only", "successfactors", "--as", "noor"])
    assert code == 1 and "FAIL ConnectorConfigError" in text
    assert "Traceback" not in text


def test_live_with_missing_variables_is_a_config_error(monkeypatch):
    monkeypatch.setenv("SMARTSHEET_MODE", "live")
    code, text = run()
    assert code == 2 and "SMARTSHEET_ACCESS_TOKEN" in text
