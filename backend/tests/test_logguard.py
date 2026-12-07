"""The httpx and signxml leaks are stopped by a logging filter, not a level pin. Negative controls: with both loggers forced to
DEBUG and a live-path SuccessFactors read (a real SAML signing and a real request, mock tenant) for a person whose id is a
canary, the id appears nowhere; with the filter removed the same run leaks it, so the test can see a leak."""

from __future__ import annotations

import logging
from dataclasses import replace

import httpx
from fastapi.testclient import TestClient

from app import logguard
from app.coach import personas
from app.settings import Settings
from app.web import create_app
from conftest import H

C_UID = "CANARYuid.77aa"


def read_as_canary(db, monkeypatch, caplog, *, guard: bool) -> str:
    people = tuple(replace(p, id=C_UID) if p.id == "noor" else p for p in personas.PERSONAS)
    monkeypatch.setattr(personas, "PERSONAS", people)
    caplog.set_level(logging.DEBUG)
    app = create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False))
    if not guard:
        logguard.uninstall()
    try:
        for name in ("httpx", "signxml", "signxml.processor", "httpcore"):
            logging.getLogger(name).setLevel(logging.DEBUG)  # an operator chasing a problem; no level pin survives this
        caplog.clear()
        with TestClient(app) as c:
            for name in ("httpx", "signxml", "signxml.processor"):
                logging.getLogger(name).setLevel(logging.DEBUG)  # lifespan start may have reset them
            if not guard:
                logguard.uninstall()
            caplog.clear()
            c.get("/api/career-runway/goals", headers=H(C_UID))  # token exchange: signs a SAML assertion for the id (the mock tenant then refuses it)
            # and the read that follows a token: the SuccessFactors client's request, with the id in the query (a stand-in tenant that answers)
            with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"d": {"results": []}}))) as sf:
                sf.get(f"https://api-sf.mock.invalid/odata/v2/Goal_7?$filter=userId eq '{C_UID}'&$select=id")
        return "\n".join(f"{r.name} {r.getMessage()}" for r in caplog.records)
    finally:
        logguard.install()


def test_the_canary_id_reaches_no_log_with_httpx_and_signxml_at_debug(db, monkeypatch, caplog):
    text = read_as_canary(db, monkeypatch, caplog, guard=True)
    assert "HTTP Request" in text  # the request lines are still logged: host, path, status
    assert any(r.name.startswith("httpx") for r in caplog.records) and C_UID not in text


def test_the_same_run_without_the_filter_leaks_the_id_so_the_control_is_real(db, monkeypatch, caplog):
    text = read_as_canary(db, monkeypatch, caplog, guard=False)
    assert C_UID in text
    assert any(r.name.startswith("signxml") and C_UID in r.getMessage() for r in caplog.records)  # the SAML NameID
    assert any(r.name == "httpx" and C_UID in r.getMessage() for r in caplog.records)  # the $filter=userId query


def test_the_filter_covers_child_loggers_and_handlers_added_later():
    logguard.install()
    root_handler = logging.Handler()
    logging.getLogger().addHandler(root_handler)
    try:
        logguard.install()  # idempotent, and picks up the new handler
        assert logguard.GUARD in root_handler.filters
        child = logging.LogRecord("signxml.some.new.child", logging.DEBUG, "", 0, "assertion", None, None)
        assert logguard.GUARD.filter(child) is False
        warn = logging.LogRecord("signxml.x", logging.WARNING, "", 0, "bad signature", None, None)
        assert logguard.GUARD.filter(warn) is True
    finally:
        logging.getLogger().removeHandler(root_handler)
