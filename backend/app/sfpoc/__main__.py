"""npm run sf:poc -- [command] [flags]

  check            (default) the original proof: token, read, create+delete a marked test goal, modifier, probe
  roundtrip        A-03: authenticate, read the test user's goals in the configured plans, note the plan ids and limits
  read-surface     A-04: Goal_<plan>, User, manager up/down, teamMembersSize, $metadata names/types/MaxLength vs the API guide and LLD-05
  sensitive        A-06: request the configured sensitive fields; record present / absent / empty / 403 / 404, never values
  write-path       A-05: insert, read back, exact-length round trips, a validation failure; --extended: merge, upsert, $batch
  purge-evidence   delete the evidence files this tool wrote

Run against the PREVIEW tenant only, as the named test user. `--fake` runs everything against in-process
fakes: no network, no credentials. Each evidence command writes a dated .md and .json to the (git-ignored)
evidence folder: SHAPE only, never values, tokens or Authorization headers. See backend/app/sfpoc/README.md.
"""

from __future__ import annotations

import argparse
import secrets
import sys
import tempfile
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path

from ..connectors.errors import ConnectorConfigError
from ..connectors.http import live_transport, make_client
from . import commands, fakes
from .auth import acquire
from .common import FAIL, OK, SKIPPED, WARN, Step
from .config import PocConfig, load
from .evidence import Evidence, purge
from .run import run

TIMEOUT_S = 30.0
COMMANDS = ("check", "roundtrip", "read-surface", "sensitive", "write-path", "purge-evidence")
_MARK = {OK: "ok  ", WARN: "warn", FAIL: "FAIL", SKIPPED: "skip"}


def _header(cfg: PocConfig, command: str, fake: bool, extra: str) -> None:
    print(f"sf:poc {command}: SuccessFactors, token flow {cfg.token_flow}" + ("   [FAKE: in-process, no network]" if fake else "   [PREVIEW: real calls]"))
    print(f"  SF API host     {cfg.sf_api_host}   company {cfg.company_id}")
    if cfg.token_flow == "ias":
        print(f"  IAS tenant      {cfg.ias_url}   dependency {cfg.dependency_name}")
    print(f"  test user       {cfg.user_id}   goal plan {cfg.test_goal_plan_id}" + (f"   {extra}" if extra else ""))
    print()


def _show(step: Step) -> None:
    print(f"  [{_MARK[step.status]}] {step.name:<34} {step.detail}", flush=True)


def _summary(steps: list[Step], report: Path | None) -> int:
    count = {s: sum(1 for x in steps if x.status == s) for s in (OK, WARN, FAIL, SKIPPED)}
    print()
    if report is not None:
        print(f"Evidence (shape only): {report} (+ .json). Keep it on an encrypted disk; delete after filing: npm run sf:poc -- purge-evidence")
    print(f"Result: {count[OK]} ok, {count[WARN]} warn, {count[FAIL]} failed, {count[SKIPPED]} skipped. Nothing secret was printed.")
    return 1 if count[FAIL] else 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sf:poc", description="SuccessFactors preview evidence harness (A-03..A-06) and token-flow proof.", epilog="Default command: check.")
    ap.add_argument("command", nargs="?", choices=COMMANDS, default="check")
    ap.add_argument("--config", default="sf-poc.toml", help="the settings file (default sf-poc.toml; start from sf-poc.example.toml)")
    ap.add_argument("--evidence-dir", metavar="DIR", help="where reports are written (default: evidence_dir in the config, else evidence/sf-poc)")
    ap.add_argument("--fake", action="store_true", help="run against in-process fakes (no network, no credentials)")
    ap.add_argument("--flow", choices=fakes.FLOWS, default="saml-keyvault", help="with --fake: which token flow the fake world uses (default saml-keyvault). Real runs take token_flow from the config")
    ap.add_argument("--as", dest="act_as", metavar="USER_ID", help="ias: act as this user instead of user_id (the IAS token must name them). saml-keyvault: must equal user_id, or the run is refused")
    ap.add_argument("--user-token-file", metavar="FILE", help="ias: use the IAS token in this file instead of signing in through the browser")
    ap.add_argument("--assertion-token", choices=("id", "access"), default="id", help="ias: which of the person's IAS tokens is the jwt-bearer assertion: the id_token (default, the SF API guide) or the access token (SAP KBA 3532791). Try both")
    ap.add_argument("--no-write", action="store_true", help="check: read only, skip creating and deleting the test goal")
    ap.add_argument("--expect-refused", action="store_true", help="check, ias: also sign in as a user OUTSIDE the pilot group and check the exchange is refused (prints the OAuth error code)")
    ap.add_argument("--write-consent", metavar='"WHO, DATE, CHANNEL"', help='write-path: required (not for --dry-run). Who OK\'d creating goals on this tenant, when, and where, e.g. "Lorence Alacar, 2026-12-01, Teams". Written into the evidence report')
    ap.add_argument("--dry-run", action="store_true", help="write-path: list exactly what would be created, changed and deleted; call nothing")
    ap.add_argument("--extended", action="store_true", help="write-path: also MERGE, UPSERT (only a goal this run created) and a read-only $batch probe")
    ap.add_argument("--yes", action="store_true", help="purge-evidence: really delete")
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(argv)
    try:
        if args.command == "purge-evidence":
            return _purge(args)
        if args.fake:
            with tempfile.TemporaryDirectory(prefix="sf-poc-fake-") as folder:
                world = fakes.make_world(flow=args.flow)
                cfg = _prepare(load(fakes.write_config(world, Path(folder))), args)
                return _execute(cfg, args, world.ias_http, world.sf_http, _fake_browser(world) if world.ias else None, world.signing_key, fake=True)
        cfg = _prepare(load(Path(args.config)), args)
        ias_http = make_client(live_transport("live"), cfg.ias_url or "", TIMEOUT_S) if cfg.token_flow == "ias" else None
        sf_http = make_client(live_transport("live"), cfg.sf_base_url, TIMEOUT_S)
        try:
            return _execute(cfg, args, ias_http, sf_http, None, None, fake=False)
        finally:
            if ias_http is not None:
                ias_http.close()
            sf_http.close()
    except ConnectorConfigError as e:
        print(f"sf:poc: {e}", file=sys.stderr)
        return 2


def _prepare(cfg: PocConfig, args: argparse.Namespace) -> PocConfig:
    """--as and --evidence-dir. Under saml-keyvault the harness acts as the configured test user and nobody else."""
    who = (args.act_as or "").strip()
    if who and cfg.token_flow == "saml-keyvault" and who != cfg.user_id:
        raise ConnectorConfigError("saml-keyvault: sf:poc mints a token only for the configured test user (user_id). --as with any other user is refused: the Key Vault key could sign for anyone, and this harness must not.")
    if who and cfg.token_flow == "ias":
        cfg = replace(cfg, user_id=who)
    if args.evidence_dir:
        cfg = replace(cfg, evidence_dir=Path(args.evidence_dir))
    return cfg


def _purge(args: argparse.Namespace) -> int:
    folder = Path(args.evidence_dir) if args.evidence_dir else _configured_evidence_dir(args)
    files = sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []
    if not args.yes:
        print(f"sf:poc purge-evidence: would delete sf:poc's report files in {folder} ({len(files)} file(s) there). Re-run with --yes.")
        return 2
    gone = purge(folder)
    print(f"sf:poc purge-evidence: deleted {len(gone)} report file(s) from {folder}." + ("" if gone else " Nothing of ours was there."))
    return 0


def _configured_evidence_dir(args: argparse.Namespace) -> Path:
    try:
        return load(Path(args.config)).evidence_dir
    except ConnectorConfigError:
        return Path("evidence/sf-poc")  # the default: no config is needed to clean up


def _fake_browser(world: fakes.FakeWorld):
    """'Signs in' at the fake IAS, then delivers the redirect to the CLI's real loopback listener."""

    def deliver(url: str) -> None:
        threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()

    return world.browser(deliver)


def _execute(cfg: PocConfig, args, ias_http, sf_http, browser, signing_key, *, fake: bool) -> int:
    command = args.command
    marker = secrets.token_hex(4)
    ev = Evidence(cfg.evidence_dir, command, fake=fake, flow=cfg.token_flow, host=cfg.sf_api_host, user_id=cfg.user_id, plans=cfg.plans)
    if command == "write-path":
        return _write_path(cfg, args, ias_http, sf_http, browser, signing_key, ev, marker, fake)
    _header(cfg, command, fake, "write test: " + ("off (--no-write)" if args.no_write else "on") if command == "check" else "")
    steps: list[Step] = []

    def add(name: str, status: str, detail: str) -> Step:
        s = Step(name, status, detail)
        steps.append(s)
        ev.step(name, status, detail)
        _show(s)
        return s

    if command == "check":
        run(cfg, ias_http=ias_http, sf_http=sf_http, user_token_file=args.user_token_file, no_write=args.no_write, expect_refused=args.expect_refused, open_browser=browser, emit=lambda s: _show(s), evidence=ev, signing_key=signing_key, assertion_token=args.assertion_token)
        steps = [Step(x["name"], x["status"], x["detail"]) for x in ev.steps]
        if fake and args.expect_refused:
            print("\nNote: the refusal code above is the FAKE IAS's choice. The real one has to be found on the preview tenant.")
    else:
        access = acquire(cfg, ias_http=ias_http, sf_http=sf_http, add=add, evidence=ev, user_token_file=args.user_token_file, open_browser=browser, signing_key=signing_key, assertion_token=args.assertion_token)
        if access is not None:
            ctx = commands.Ctx(cfg, access.sf, ev, add)
            try:
                {"roundtrip": commands.roundtrip, "read-surface": commands.read_surface, "sensitive": commands.sensitive}[command](ctx)
            except Exception as e:  # a harness error must still leave a report; the class only
                add("harness", FAIL, type(e).__name__)
    return _summary(steps, ev.write())


def _consent(text: str | None) -> str | None:
    """The consent reference: who OK'd the writes, when, and in which channel (three non-empty, comma-separated parts)."""
    parts = [p.strip() for p in (text or "").split(",")]
    if len(parts) < 3 or not all(parts) or len(text or "") > 200:
        return None
    return ", ".join(parts)[:200]


def _write_path(cfg, args, ias_http, sf_http, browser, signing_key, ev: Evidence, marker: str, fake: bool) -> int:
    ops = commands.plan_operations(cfg, marker, args.extended)
    if args.dry_run:
        if _consent(args.write_consent):
            ev.header["write_consent"] = _consent(args.write_consent)  # recorded if given; a dry run doesn't need it
        _header(cfg, "write-path --dry-run", fake, f"marker [sf:poc {marker}]")
        print("  Would do exactly this, and nothing else (no call is made now):")
        for op in ops:
            print(f"    {op.kind:<7} {op.what}")
        ev.findings["Dry run: what would be created, changed and deleted"] = [{"kind": o.kind, "what": o.what} for o in ops]
        ev.step("dry run", OK, "listed; no call made")
        print()
        print(f"Evidence (shape only): {ev.write()}")
        return 0
    consent = _consent(args.write_consent)
    if consent is None:
        print(
            "sf:poc write-path creates goals on the tenant. It refuses to run without --write-consent \"<who, date, channel>\" (three parts, e.g. \"Lorence Alacar, 2026-12-01, Teams\").\n"
            "Get Lorence's or Rizing's OK first, and ask whether creating a goal on preview triggers workflows or notifications.\n"
            "Use --dry-run to show them exactly what it would do.",
            file=sys.stderr,
        )
        return 2
    ev.header["write_consent"] = consent
    _header(cfg, "write-path" + (" --extended" if args.extended else ""), fake, f"marker [sf:poc {marker}]")
    steps: list[Step] = []

    def add(name: str, status: str, detail: str) -> Step:
        s = Step(name, status, detail)
        steps.append(s)
        ev.step(name, status, detail)
        _show(s)
        return s

    access = acquire(cfg, ias_http=ias_http, sf_http=sf_http, add=add, evidence=ev, user_token_file=args.user_token_file, open_browser=browser, signing_key=signing_key, assertion_token=args.assertion_token)
    if access is not None:
        try:
            commands.write_path(commands.Ctx(cfg, access.sf, ev, add), marker, extended=args.extended)
        except Exception as e:  # the cleanup already ran in write_path's finally; say what happened, class only
            add("harness", FAIL, type(e).__name__)
    return _summary(steps, ev.write())


if __name__ == "__main__":
    sys.exit(main())
