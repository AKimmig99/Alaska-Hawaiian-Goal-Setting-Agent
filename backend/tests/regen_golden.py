"""Rebuild the golden-parity snapshot outside pytest: print its digests, dump its sections, or re-baseline.

Run from the backend folder, with the same Python as the tests:

    python3 tests/regen_golden.py                    # print each section's SHA-256 and item count
    python3 tests/regen_golden.py --dump DIR         # also write DIR/<section>.json (the exact serialisation that is hashed)
                                                     # and DIR/_structure.json (items per persona), for golden_compare.py
    python3 tests/regen_golden.py --write            # rewrite tests/fixtures/golden_parity.json's sections and sha256
    python3 tests/regen_golden.py --write --why TXT  # ... and add a `rebaselines` entry saying why

Inputs, all in the checkout: tests/golden_snapshot.py (what is captured), the scripted coach's words
(app/coach/agent_config.yaml), the personas (app/coach/personas.yaml), and the mock data (the
SuccessFactors, Graph and Smartsheet fixtures under app/connectors/*/fixtures/). The snapshot is offline
and deterministic: running this twice gives the same digests, and test_golden_parity.py compares them.
Regenerate only for an intended behaviour change, and say why in the commit and the PR.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]  # tests/ (golden_snapshot, conftest helpers) and backend/ (app)

MANIFEST = HERE / "fixtures" / "golden_parity.json"


def _offline() -> None:
    """The isolation conftest.py's autouse fixture gives every test: mock connectors, no telemetry, no LLM."""
    for name in list(os.environ):
        if name.startswith(("SF_", "SMARTSHEET_", "GRAPH_", "CONNECTORS_", "ANTHROPIC_", "GOAL_COACH_LLM_", "GOAL_COACH_MODE", "TELEMETRY_", "LANGFUSE_", "OTEL_", "AZURE_TRACING_")):
            del os.environ[name]
    os.environ["DEMO_RESET_ENABLED"] = "1"


def _structure() -> dict:
    """Per persona, how many items it contributes to the golden and conversations (paths) and reflections
    (contexts) sections, so golden_compare.py can split those sections back into people."""
    import sf_mock  # noqa: PLC0415
    from app.coach.personas import PERSONAS  # noqa: PLC0415
    from app.patterns import find_threads  # noqa: PLC0415
    from conftest import all_answer_paths  # noqa: PLC0415

    return {
        p.id: {
            "family": p.role_family,
            "paths": len(all_answer_paths(p)) + 1,
            "contexts": len(find_threads(sf_mock.own.goals_for(p.id), p.role_family, 2027)) + 4,
        }
        for p in PERSONAS
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dump", metavar="DIR", help="write each section's serialised JSON to DIR/<section>.json")
    ap.add_argument("--write", action="store_true", help="rewrite the manifest's sections and sha256")
    ap.add_argument("--why", metavar="TEXT", help="with --write: record a `rebaselines` entry with this text")
    args = ap.parse_args()

    _offline()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["CONNECTORS_SNAPSHOT_DIR"] = str(Path(tmp) / "connectors")
        import golden_snapshot  # noqa: PLC0415 - after the environment is set

        out = golden_snapshot.build(Path(tmp))
    digests = golden_snapshot.digests(out)
    sizes = {k: len(v) if hasattr(v, "__len__") else 1 for k, v in out.items()}
    for k in sorted(sizes):
        print(f"{k:14} {sizes[k]:6}  {digests[k]}")
    print(f"{'__all__':14} {'':6}  {digests['__all__']}")
    if args.dump:
        dest = Path(args.dump)
        dest.mkdir(parents=True, exist_ok=True)
        for k, v in out.items():
            (dest / f"{k}.json").write_text(golden_snapshot.serialise(v), encoding="utf-8")
        (dest / "_structure.json").write_text(json.dumps(_structure(), indent=1), encoding="utf-8")
    if args.write:
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
        changed = sorted(k for k in digests if m["sha256"].get(k) != digests[k])
        m["sections"], m["sha256"] = dict(sorted(sizes.items())), dict(sorted(digests.items()))
        if args.why:
            m.setdefault("rebaselines", []).append({"sections": changed, "why": args.why})
        MANIFEST.write_text(json.dumps(m, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {MANIFEST.relative_to(HERE.parent)}; changed: {changed}")


if __name__ == "__main__":
    main()
