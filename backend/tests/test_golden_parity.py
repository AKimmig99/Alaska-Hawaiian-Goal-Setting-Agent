"""Golden parity: the scripted coach's behaviour is byte-identical to the baseline, with telemetry
off and on (console, and otlp to a fake endpoint).

tests/golden_snapshot.py rebuilds the full behaviour snapshot: every draft path, every conversation
with every invalid event probed at every step, every reflection path, the SMART notes, the stage
sizing, request validation over the API and the OpenAPI document. Each section's SHA-256 must match
tests/fixtures/golden_parity.json, which was taken from the baseline at commit 73fec44, before the
agent_config.yaml move. A mismatch names the section that changed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import telemetry
from fake_otlp import FakeOtlp

import golden_snapshot

MANIFEST = json.loads((Path(__file__).parent / "fixtures" / "golden_parity.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("exporter", ["none", "console", "otlp"])
def test_the_scripted_coach_is_byte_identical_to_the_baseline(exporter, tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("TELEMETRY_EXPORTER", exporter)
    endpoint = FakeOtlp()
    monkeypatch.setenv("LANGFUSE_HOST", endpoint.host)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-parity")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-parity")
    out = golden_snapshot.build(tmp_path)
    assert {k: len(v) if hasattr(v, "__len__") else 1 for k, v in out.items()} == MANIFEST["sections"]
    got = golden_snapshot.digests(out)
    changed = [k for k, v in MANIFEST["sha256"].items() if got.get(k) != v]
    assert not changed, f"scripted behaviour changed in: {changed}"
    printed = capfd.readouterr().out
    if exporter == "console":
        assert printed.count('"name": "coach.turn"') >= 20  # telemetry really ran alongside (34 API turns)
    elif exporter == "otlp":
        assert '"name": "coach.turn"' not in printed
        assert endpoint.span_names().count("coach.turn") >= 20  # the batch went out at shutdown
    else:
        assert '"name": "coach.turn"' not in printed and not telemetry.enabled()
    endpoint.close()
