"""The credential split for the job-description library, as structure (LLD-04, CON18). Static where possible.

The Graph credential and the library code belong to the refresh CronJob; the web process never imports them, the job never
holds SuccessFactors, and `JD_*` is read in exactly one module.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
FORBIDDEN = ("app.jobs", "app.connectors.graph.library", "app.connectors.graph.fake_library")


def module_file(name: str) -> Path | None:
    base = BACKEND.joinpath(*name.split("."))
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return None


def runtime_nodes(node: ast.AST):
    """ast.walk, minus `if TYPE_CHECKING:` bodies (type-only imports never run)."""
    yield node
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If) and isinstance(child.test, ast.Name) and child.test.id == "TYPE_CHECKING":
            for other in child.orelse:
                yield from runtime_nodes(other)
            continue
        yield from runtime_nodes(child)


def imported(name: str) -> set[str]:
    """Every app.* module this module imports, anywhere in its source (function-level and lazy imports too)."""
    path = module_file(name)
    assert path is not None, name
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found: set[str] = set()
    for node in runtime_nodes(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets = [(a.name, []) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1])
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            targets = [(module, [a.name for a in node.names])]
        else:
            continue
        for module, names in targets:
            if not module.startswith("app"):
                continue
            found.add(module)
            found |= {f"{module}.{n}" for n in names if module_file(f"{module}.{n}")}
    # importing app.a.b.c imports the packages app, app.a, app.a.b first
    for m in list(found):
        parts = m.split(".")
        found |= {".".join(parts[:i]) for i in range(1, len(parts))}
    return {m for m in found if module_file(m)}


def closure(root: str) -> set[str]:
    seen, todo = {root}, [root]
    while todo:
        for m in imported(todo.pop()):
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return seen


def forbidden_in(modules: set[str]) -> list[str]:
    return sorted(m for m in modules if any(m == f or m.startswith(f + ".") for f in FORBIDDEN))


def test_the_walker_sees_lazy_and_relative_imports():
    # app.web reaches graph.client through registry -> (lazy) refresh: pre-existing, allowed, and a check of the walker itself.
    web = closure("app.web")
    assert {"app.connectors.registry", "app.connectors.refresh", "app.connectors.graph.client", "app.rolecontext.store"} <= web
    job = closure("app.jobs.refresh_content")
    assert "app.connectors.graph.library" in job and "app.connectors.con18" in job


def test_the_web_process_never_imports_the_job_or_the_library_reader():
    assert forbidden_in(closure("app.web")) == []


def test_the_web_import_graph_loads_no_job_code_at_runtime():
    code = "import sys, app.web; print(sorted(m for m in sys.modules if m.startswith(('app.jobs', 'app.connectors.graph.library', 'app.connectors.graph.fake_library'))))"
    done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


@pytest.mark.parametrize("path", sorted((APP / "rolecontext").glob("*.py")), ids=lambda p: p.name)
def test_the_shared_role_context_package_imports_none_of_them(path):
    module = f"app.rolecontext.{path.stem}" if path.stem != "__init__" else "app.rolecontext"
    assert forbidden_in(imported(module)) == []


def test_the_fake_graph_does_not_load_the_fake_library_for_the_web():
    # registry -> refresh -> graph.fake is in the web closure; fake.py may name FakeLibrary for typing only.
    assert "app.connectors.graph.fake_library" not in imported("app.connectors.graph.fake")


def test_the_refresh_job_refuses_to_start_with_a_successfactors_credential():
    for var in ("SF_KEYVAULT_KEY_ID", "SF_IAS_PRIVATE_KEY_PATH"):
        done = subprocess.run(
            [sys.executable, "-m", "app.jobs.refresh_content", "--fake", "--dry-run"], cwd=BACKEND, capture_output=True, text=True, timeout=120,
            env={"PATH": "/usr/bin:/bin", var: "x", "GOAL_COACH_DB_URL": "sqlite://"},
        )
        assert done.returncode == 1 and var in done.stderr and "CON18" in done.stderr
        assert done.stdout == ""


def test_importing_the_job_modules_never_loads_successfactors():
    code = (
        "import sys, importlib\n"
        "for m in ('app.jobs', 'app.jobs.jd_config', 'app.jobs.refresh_content', 'app.jobs.jd_export', 'app.jobs.jd_check_config', 'app.connectors.graph.library', 'app.connectors.graph.fake_library'):\n"
        "    importlib.import_module(m)\n"
        "print(sorted(m for m in sys.modules if m.startswith('app.connectors.successfactors')))"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_the_job_side_modules_import_no_successfactors_even_statically():
    for module in closure("app.jobs.refresh_content") | closure("app.jobs.jd_export") | closure("app.jobs.jd_check_config"):
        assert not module.startswith("app.connectors.successfactors"), module
        assert module not in ("app.web", "app.connectors.registry"), module


def test_jd_variables_are_read_only_in_jd_config():
    pattern = re.compile(r"""["']JD_[A-Z_]+["']""")
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        if path.name == "jd_config.py" and path.parent.name == "jobs":
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(APP)))
    # Messages and docs may name a variable inside prose, but a quoted JD_* name is a read: only jd_config.py has them,
    # plus the two commands that print a variable's NAME in a message (checked below to never subscript the environment).
    assert set(offenders) <= {"jobs/jd_check_config.py", "jobs/refresh_content.py"}, offenders
    for name in ("jd_check_config.py", "refresh_content.py", "jd_export.py"):
        source = (APP / "jobs" / name).read_text(encoding="utf-8")
        assert not re.search(r"""(environ|env)\s*(\.get\(|\[)\s*["']JD_""", source), name


def test_no_client_secret_path_exists_for_the_library():
    source = (APP / "jobs" / "jd_config.py").read_text(encoding="utf-8")
    assert "JD_CLIENT_SECRET" not in source
    from app.jobs.jd_config import NAMES

    assert not [n for n in NAMES if "SECRET" in n or "PASSWORD" in n or n.endswith("_TOKEN")]
