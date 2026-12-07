"""The test-wide network guard works, and building the app in mock mode never builds a real transport."""

from __future__ import annotations

import socket

import httpx
import pytest

from conftest import NetworkBlocked


def test_the_guard_blocks_sockets_and_httpx():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(NetworkBlocked):
            s.connect(("127.0.0.1", 9))
    finally:
        s.close()
    with pytest.raises(NetworkBlocked):
        httpx.Client().get("https://example.invalid/")


def test_mock_app_never_constructs_a_real_transport(client, monkeypatch):
    from app.connectors import http

    def refuse(mode):  # pragma: no cover - failing is the point
        raise AssertionError("live transport requested in mock mode")

    monkeypatch.setattr(http, "live_transport", refuse)
    for path in ("/api/career-runway/goals", "/api/grounding", "/api/team"):
        assert client.get(path, headers={"X-Demo-Persona": "ken"}).status_code == 200
    statuses = client.get("/api/connectors/status").json()["connectors"]
    assert {c["mode"] for c in statuses} == {"mock"}


def test_live_transport_refuses_unless_live():
    from app.connectors.http import live_transport

    with pytest.raises(RuntimeError):
        live_transport("mock")
