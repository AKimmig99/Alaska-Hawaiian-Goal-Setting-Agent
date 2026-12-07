"""Show what the model would be given: the stored role contexts, the rejected files, and which titles match.

    python -m app.jobs.jd_export [--json] [--fake] [--titles FILE]       (npm run jd:export)

Reads the database only (no network, no schema created, nothing written). Prints
  (a) every stored ok context in the shape the agent receives as `role_context` minus job_title:
      source_title, source_version (YYYY-MM-DD: the file's date, else the fetch date), summary, responsibilities, skills;
  (b) the rejected / ambiguous / no-heading files: title, status, reason category (never text);
  (c) the SuccessFactors titles run through rolecontext.matching.match_role with the alias map: matched or unmatched, with
      the reason category. Mock mode (JD_MODE unset or mock, or --fake) uses the role titles of the demo personas; live
      reads one title per line from --titles FILE (no SuccessFactors call is made here).
(a) is the cleaned JD text on purpose: this is the review command for the people who own the library. Exit 0, or 1 when a
configuration file does not load.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from ..connectors.errors import ConnectorConfigError
from ..db import open_engine
from ..rolecontext.matching import load_aliases, match_role
from ..rolecontext.model import OK, RoleContextRecord
from ..rolecontext.store import RoleContextRepo
from ..settings import Settings
from . import read_engine
from .jd_config import MOCK, mode_of, option_files


def context_json(rec: RoleContextRecord) -> dict:
    """The agent's role_context without job_title (that one is the person's own SuccessFactors title)."""
    return {
        "source_title": rec.display_title,
        "source_version": (rec.source_modified or rec.fetched_at)[:10],
        "summary": rec.sections.get("summary"),
        "responsibilities": rec.sections.get("responsibilities"),
        "skills": rec.sections.get("skills"),
    }


def _titles(path: str | None, mock: bool) -> list[str] | None:
    if path:
        return [t for t in (line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines()) if t and not t.startswith("#")]
    if mock:
        from ..coach.personas import PERSONAS

        return sorted({p.role_title for p in PERSONAS})
    return None


def report(env: Mapping[str, str], fake: bool, titles_file: str | None) -> dict:
    mock = fake or mode_of(env) == MOCK
    url = (env.get("GOAL_COACH_DB_URL") or "").strip() or Settings().db_url
    engine = read_engine(url) or open_engine("sqlite://", auto_migrate=True)  # no table yet: an empty in-memory one, nothing created on disk
    repo = RoleContextRepo(engine)
    records = repo.all()
    out: dict = {
        "contexts": [context_json(r) for r in records if r.status == OK],
        "rejected": [{"title": r.display_title, "status": r.status, "reason": r.reason} for r in records if r.status != OK],
        "sf_titles": None,
    }
    titles = _titles(titles_file, mock)
    if titles is not None:
        aliases = load_aliases(option_files(env)[1])
        rows = []
        for title in titles:
            m = match_role(title, repo, aliases)
            rows.append({"title": title, "outcome": m.outcome, "via": m.via, "reason": m.reason})
        out["sf_titles"] = rows
    return out


def render(data: dict) -> str:
    lines = [f"Stored role contexts that would reach the model: {len(data['contexts'])}"]
    for c in data["contexts"]:
        lines += ["", f"== {c['source_title']} (version {c['source_version']})"]
        for key in ("summary", "responsibilities", "skills"):
            if c[key]:
                lines += [f"-- {key}", c[key]]
    lines += ["", f"Rejected or unusable files: {len(data['rejected'])}"]
    lines += [f"  {r['title']}: {r['status']}" + (f" / {r['reason']}" if r["reason"] else "") for r in data["rejected"]]
    if data["sf_titles"] is None:
        lines += ["", "SuccessFactors titles: not shown (live mode: pass --titles FILE, one title per line)."]
    else:
        lines += ["", f"SuccessFactors titles against the library: {len(data['sf_titles'])}"]
        for r in data["sf_titles"]:
            detail = f"via {r['via']}" if r["outcome"] == "matched" else r["reason"]
            lines.append(f"  {r['title']}: {r['outcome']} ({detail})")
    return "\n".join(lines)


def run(argv: list[str] | None = None, env: Mapping[str, str] | None = None, out: TextIO | None = None, err: TextIO | None = None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="jd_export", description="Show the stored role contexts as the model would receive them.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fake", action="store_true", help="mock mode whatever the environment says")
    parser.add_argument("--titles", metavar="FILE", help="SuccessFactors titles, one per line (live mode)")
    args = parser.parse_args(argv)
    try:
        data = report(env, args.fake, args.titles)
    except ConnectorConfigError as e:
        print(f"jd_export: configuration error: {e}", file=err)
        return 1
    except Exception as e:  # noqa: BLE001 - a file that does not load: say which kind, never its content
        print(f"jd_export: could not build the report: {type(e).__name__}.", file=err)
        return 1
    print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else render(data), file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
