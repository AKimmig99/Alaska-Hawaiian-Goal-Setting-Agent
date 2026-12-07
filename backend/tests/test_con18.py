"""CON18 in structure: the unattended refresh job can't reach SuccessFactors, and SuccessFactors can
only be read as a person. Static checks, so a later edit that breaks the split fails here."""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path

from app.connectors import config as cfgmod
from app.connectors.refresh import PLAN_YEAR as REFRESH_YEAR
from app.connectors.successfactors.client import SuccessFactorsClient
from app.coach.reference import PLAN_YEAR

CONNECTORS = Path(__file__).resolve().parents[1] / "app" / "connectors"
JOB_SIDE = [CONNECTORS / "refresh.py", *sorted((CONNECTORS / "smartsheet").glob("*.py")), *sorted((CONNECTORS / "graph").glob("*.py"))]


def imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            out.add(("." * node.level) + (node.module or ""))
            out |= {a.name for a in node.names}
    return out


def test_the_refresh_job_and_its_connectors_never_import_successfactors():
    assert JOB_SIDE
    for path in JOB_SIDE:
        names = imports(path)
        assert not [n for n in names if "successfactors" in n.lower() or n in {"registry", "web"}], path.name


def test_the_refresh_config_holds_no_successfactors_credentials():
    fields = {f.name for f in dataclasses.fields(cfgmod.RefreshConfig)}
    assert fields == {"smartsheet", "graph", "max_age_days"}
    for nested in (cfgmod.SmartsheetConfig, cfgmod.GraphConfig):
        assert not [f.name for f in dataclasses.fields(nested) if f.name.startswith("sf") or "saml" in f.name]


def test_a_successfactors_client_needs_a_per_person_token_provider():
    params = inspect.signature(SuccessFactorsClient).parameters
    assert "token_provider" in params and params["token_provider"].default is inspect.Parameter.empty


def test_the_snapshots_are_for_the_coachs_plan_year():
    assert REFRESH_YEAR == PLAN_YEAR
