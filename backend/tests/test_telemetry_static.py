"""Static checks for G-12 telemetry, run with `npm run test:api` (and so in CI):

- no auto-instrumentation, installed or required: opentelemetry-instrumentation-*,
  opentelemetry-distro (and no Azure Monitor tracing or Langfuse SDK);
- the code is parsed (ast), not grepped: no import of an opentelemetry module outside
  backend/app/telemetry/, whether by `import`, `from ... import`, `importlib.import_module(...)` or
  `__import__(...)` with a string, and no tracer or span API call there;
- nothing anywhere registers a global tracer, logger or meter provider, or makes a LoggingHandler;
- no `opentelemetry-instrument` in any launch command (package.json, scripts/, CI, Dockerfiles).
"""

from __future__ import annotations

import ast
import importlib.metadata
import json
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
APP = BACKEND / "app"
TELEMETRY = APP / "telemetry"

BANNED_DISTRIBUTION = re.compile(r"^(opentelemetry-instrumentation(-.*)?|opentelemetry-distro|azure-monitor-opentelemetry(-.*)?|azure-core-tracing-opentelemetry|langfuse)$")
REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", re.M)
SPAN_CALLS = {"get_tracer", "start_span", "start_as_current_span", "use_span", "set_tracer_provider", "get_tracer_provider"}
GLOBAL_CALLS = {"set_tracer_provider", "set_logger_provider", "set_meter_provider", "LoggingHandler"}


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _call_name(node: ast.Call) -> str | None:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None


def otel_imports(tree: ast.AST) -> list[str]:
    """Every way the code below can load an opentelemetry module."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] == "opentelemetry"]
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "opentelemetry":
            found.append(node.module)
        elif isinstance(node, ast.Call) and _call_name(node) in ("import_module", "__import__"):
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.split(".")[0] == "opentelemetry":
                    found.append(arg.value)
    return found


def calls(tree: ast.AST, names: set[str]) -> list[str]:
    return [n for node in ast.walk(tree) if isinstance(node, ast.Call) and (n := _call_name(node)) in names]


def _parsed(exclude_telemetry: bool) -> list[tuple[Path, ast.AST]]:
    paths = [p for p in APP.rglob("*.py") if not (exclude_telemetry and TELEMETRY in p.parents)]
    return [(p, ast.parse(p.read_text(encoding="utf-8"), filename=str(p))) for p in paths]


def test_no_auto_instrumentation_is_installed():
    installed = {_normal(d.metadata["Name"]) for d in importlib.metadata.distributions() if d.metadata["Name"]}
    assert not sorted(n for n in installed if BANNED_DISTRIBUTION.match(n))


def test_no_auto_instrumentation_is_required():
    files = sorted(BACKEND.glob("requirements*.txt"))
    assert files
    for path in files:
        names = [_normal(m) for m in REQUIREMENT_NAME.findall(path.read_text(encoding="utf-8"))]
        assert not [n for n in names if BANNED_DISTRIBUTION.match(n)], path.name


def test_no_opentelemetry_import_or_span_api_outside_the_telemetry_package():
    for path, tree in _parsed(exclude_telemetry=True):
        where = path.relative_to(REPO)
        assert not otel_imports(tree), f"{where} loads OpenTelemetry: use app.telemetry.span()"
        assert not calls(tree, SPAN_CALLS), f"{where} calls the tracer/span API: use app.telemetry.span()"


def test_nothing_registers_a_global_provider_or_makes_an_otel_log_handler():
    for path, tree in _parsed(exclude_telemetry=False):
        assert not calls(tree, GLOBAL_CALLS), path.relative_to(REPO)
        imported = [a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names]
        assert "LoggingHandler" not in imported, path.relative_to(REPO)


def test_no_opentelemetry_instrument_in_any_launch_command():
    package = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
    launch = [*package.get("scripts", {}).values()]
    paths = [*REPO.glob("scripts/*"), *REPO.glob(".github/workflows/*"), *REPO.glob("Dockerfile*"), *REPO.glob("backend/Dockerfile*"), *REPO.glob("Procfile")]
    launch += [p.read_text(encoding="utf-8") for p in paths if p.is_file()]
    assert launch
    assert not [cmd for cmd in launch if "opentelemetry-instrument" in cmd]


def test_the_checks_themselves_bite():
    """Each check catches what it is for, so a passing run means something."""
    sneaky = ast.parse(
        "import opentelemetry.trace\n"
        "from opentelemetry.sdk import trace\n"
        "import importlib\n"
        "m = importlib.import_module('opentelemetry.sdk.trace')\n"
        "n = __import__('opentelemetry')\n"
        "def f():\n"
        "    from opentelemetry import trace as t\n"
        "    t.get_tracer('x').start_as_current_span('y')\n"
        "    t.set_tracer_provider(None)\n"
        "    logging.getLogger().addHandler(LoggingHandler())\n"
    )
    assert otel_imports(sneaky) == ["opentelemetry.trace", "opentelemetry.sdk", "opentelemetry.sdk.trace", "opentelemetry", "opentelemetry"]
    assert set(calls(sneaky, SPAN_CALLS)) == {"get_tracer", "start_as_current_span", "set_tracer_provider"}
    assert set(calls(sneaky, GLOBAL_CALLS)) == {"set_tracer_provider", "LoggingHandler"}
    assert not otel_imports(ast.parse("import opentelemetrylike\nx = 'opentelemetry'\n"))
    for name in ("opentelemetry-instrumentation-fastapi", "opentelemetry-instrumentation", "opentelemetry-distro", "langfuse"):
        assert BANNED_DISTRIBUTION.match(_normal(name)), name
    for name in ("opentelemetry-sdk", "opentelemetry-api", "distro"):
        assert not BANNED_DISTRIBUTION.match(_normal(name)), name
    assert [_normal(m) for m in REQUIREMENT_NAME.findall("# comment\nopentelemetry_distro==1\n")] == ["opentelemetry-distro"]
