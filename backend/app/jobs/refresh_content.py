"""goals-refresh: the job-description library refresh (LLD-04). Reads the library, writes `role_contexts`.

    python -m app.jobs.refresh_content [--fake] [--dry-run]        (from backend/; npm run jd:refresh -- --fake --dry-run)

Deployment (LLD-04): the CronJob `goals-refresh`, `concurrencyPolicy: Forbid` (a refresh that overruns must not start a
second copy on top of itself), about monthly. Idempotent: a re-run with nothing changed in the library downloads nothing and
changes nothing; it is safe to re-run after a partial failure. The Graph credential (a certificate and its key, mounted as
files, `JD_*` in jd_config.py) is mounted on this CronJob only, never on goals-web. CON18: the first call is
`startup_check_cron()`; the job holds no SuccessFactors credential and imports nothing under app.connectors.successfactors.

What it does: resolve the site and library, list the .docx files (paged, Retry-After honoured), group them by normalised title
(two files with one title become ONE row, status 'ambiguous' / reason 'duplicate_title', nothing downloaded), skip a file whose
stored (item id, eTag) equals the listed pair, download the rest, clean them (rolecontext/clean.py) and upsert one row per
title. Rows whose title left the library are pruned, but only after a complete listing and never when it holds no .docx file
(that is an error, exit 2, nothing pruned). One bad file never stops the others.

--fake      mock configuration whatever the environment says (the in-process fake library; reads no JD_* credential).
--dry-run   writes nothing, not even the schema; prints what would change (it still reads the library).

Output is counts, titles (file names minus .docx) and reason CATEGORIES only: never file content, section text, matched text,
tokens or other file names. Exit codes: 0 ok, 1 configuration error, 2 partial failure (or nothing to refresh).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TextIO

import httpx

from ..connectors.con18 import Con18Violation, startup_check_cron
from ..connectors.errors import ConnectorConfigError, ConnectorError
from ..connectors.graph.client import GraphClient
from ..connectors.graph.fake import FakeGraph
from ..connectors.graph.fake_library import FakeLibrary
from ..connectors.graph.library import JdLibrary, LibraryItem
from ..connectors.http import Sleeper, live_transport, make_client
from ..db import env_engine
from ..rolecontext.clean import CleanerConfig, clean_docx, load_cleaner_config
from ..rolecontext.model import AMBIGUOUS, OK, REJECTED, RoleContextRecord
from ..rolecontext.store import RoleContextRepo
from ..rolecontext.titles import group_titles, normalise_title, title_from_filename
from ..settings import Settings
from . import read_engine
from .jd_config import JdConfig, load

log = logging.getLogger("goal_coach.jobs.refresh_content")
Wrap = Callable[[httpx.BaseTransport, str], httpx.BaseTransport]

OK_EXIT, CONFIG_EXIT, PARTIAL_EXIT = 0, 1, 2


@dataclass
class Line:
    title: str
    action: str  # add | update | unchanged | remove | ambiguous | failed
    status: str | None = None
    reason: str | None = None


def build_library(cfg: JdConfig, *, fake_library: FakeLibrary | None = None, wrap: Wrap | None = None, sleeper: Sleeper | None = None) -> tuple[JdLibrary, httpx.Client]:
    """The reader over the one GraphClient. Live: the real transport and the certificate assertion (key and
    certificate read from the configured files). Mock: the fake over httpx.MockTransport."""
    cert = None
    if cfg.live:
        transport: httpx.BaseTransport = live_transport(cfg.mode)
        assert cfg.cert_path and cfg.key_path
        try:
            cert = (cfg.key_path.read_bytes(), cfg.cert_path.read_bytes())
        except OSError as e:
            raise ConnectorConfigError("JD_CLIENT_CERT_PATH or JD_CLIENT_KEY_PATH can't be read.") from e
    else:
        fake = FakeGraph(
            graph_base_url=cfg.api_base_url, login_base_url=cfg.login_base_url, tenant_id=cfg.tenant_id,
            client_id=cfg.client_id, client_secret=cfg.client_secret or "", library=fake_library or FakeLibrary(),
        )
        transport = httpx.MockTransport(fake)  # type: ignore[arg-type]
    if wrap is not None:
        transport = wrap(transport, "graph")
    http = make_client(transport, cfg.api_base_url, cfg.timeout_s)
    client = GraphClient(
        http, login_base_url=cfg.login_base_url, tenant_id=cfg.tenant_id, client_id=cfg.client_id, client_secret=cfg.client_secret,
        cert=cert, columns={}, sleeper=sleeper or time.sleep, mock=not cfg.live,
    )
    return JdLibrary(client, library_name=cfg.library_name, site_id=cfg.site_id, site_host=cfg.site_host, site_path=cfg.site_path, folder=cfg.folder), http


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _fmt(line: Line) -> str:
    tag = "" if line.status is None else f" [{line.status}{'/' + line.reason if line.reason else ''}]"
    return f"  {line.title} -> {line.action}{tag}"


def _tidy(counts: Mapping[str, int]) -> str:
    return " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"


def run(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    modules: Iterable[str] | None = None,
    fake_library: FakeLibrary | None = None,
    wrap: Wrap | None = None,
    sleeper: Sleeper | None = None,
    engine=None,
    now: Callable[[], datetime] | None = None,
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="refresh_content", description="Refresh role_contexts from the job-description library.")
    parser.add_argument("--fake", action="store_true", help="use the in-process fake library whatever the environment says")
    parser.add_argument("--dry-run", action="store_true", help="write nothing; print what would change")
    args = parser.parse_args(argv)

    try:
        startup_check_cron(env, modules)  # CON18: first call. This job never holds SuccessFactors signing.
    except Con18Violation as e:
        print(f"refresh_content: {e}", file=err)
        return CONFIG_EXIT
    try:
        cfg = load(env, force_mock=args.fake)
        cleaner = load_cleaner_config(cfg.headings_file)
        library, http = build_library(cfg, fake_library=fake_library, wrap=wrap, sleeper=sleeper)
    except ConnectorConfigError as e:
        print(f"refresh_content: configuration error: {e}", file=err)
        return CONFIG_EXIT
    except Exception as e:  # noqa: BLE001 - a headings file that won't load: name the kind, never its content
        print(f"refresh_content: configuration error: {type(e).__name__} while loading the configuration.", file=err)
        return CONFIG_EXIT

    url = (env.get("GOAL_COACH_DB_URL") or "").strip() or Settings().db_url
    try:
        return _refresh(cfg, cleaner, library, url, env, args.dry_run, out, err, engine, now or (lambda: datetime.now(timezone.utc)))
    except ConnectorConfigError as e:
        print(f"refresh_content: configuration error: {e}", file=err)
        return CONFIG_EXIT
    except ConnectorError as e:
        print(f"refresh_content: the library could not be read: {e.code} ({e.http_status}).", file=err)
        return PARTIAL_EXIT
    finally:
        http.close()


def _refresh(cfg: JdConfig, cleaner: CleanerConfig, library: JdLibrary, db_url: str, env: Mapping[str, str], dry: bool, out: TextIO, err: TextIO, engine, now: Callable[[], datetime]) -> int:
    listing = library.list_docx()
    skipped = dict(listing.skipped)
    titles: dict[str, str] = {}
    items: dict[str, LibraryItem] = {}
    for item in listing.items:
        title = title_from_filename(item.name)
        if not normalise_title(title):
            skipped["untitled"] = skipped.get("untitled", 0) + 1
            continue
        titles[item.id] = title
        items[item.id] = item
    print(f"refresh_content: {cfg.mode} library, {listing.pages} page(s), {len(items)} .docx file(s); skipped: {_tidy(skipped)}.", file=out)
    if not items:
        # Never prune on an empty listing: a wrong folder or a permission problem must not wipe the table.
        print("refresh_content: the library lists no .docx files; nothing changed, nothing pruned.", file=err)
        return PARTIAL_EXIT

    if dry:
        engine = engine or read_engine(db_url)
        repo = RoleContextRepo(engine) if engine is not None else None
    else:
        engine = engine or env_engine(env, url=db_url)  # creates no schema unless GOAL_COACH_AUTO_MIGRATE=1: the migration Job did
        repo = RoleContextRepo(engine)
    stored = repo.state() if repo else {}
    stamp = _iso(now())
    lines: list[Line] = []
    failed = 0
    writes: list[RoleContextRecord] = []
    touches: list[str] = []

    for key, ids in group_titles(titles).items():
        group = [items[i] for i in ids]
        if len(group) > 1:
            display = min(titles[i] for i in ids)
            pair = (",".join(ids), ",".join(items[i].etag for i in ids))
            lines.append(Line(display, "ambiguous", AMBIGUOUS, "duplicate_title"))
            if stored.get(key) != pair:
                writes.append(RoleContextRecord(key, display, pair[0], pair[1], None, AMBIGUOUS, "duplicate_title", {}, stamp))
            continue
        item = group[0]
        title = titles[item.id]
        if stored.get(key) == (item.id, item.etag):
            prior = repo.get(key) if repo else None
            lines.append(Line(title, "unchanged", prior.status if prior else None, prior.reason if prior else None))
            touches.append(key)
            continue
        try:
            data = library.download(item)
        except ConnectorError as e:
            failed += 1
            lines.append(Line(title, "failed", "download", e.code))
            log.warning("download failed: %s", e.code)
            continue
        try:
            result = clean_docx(data, cleaner)
            status, reason, sections = result.status, result.reason, dict(result.sections)
        except Exception:  # noqa: BLE001 - fail closed: a file the cleaner chokes on is unreadable, never content
            status, reason, sections = REJECTED, "unreadable", {}
        lines.append(Line(title, "update" if key in stored else "add", status, reason))
        writes.append(RoleContextRecord(key, title, item.id, item.etag, item.modified, status, reason, sections if status == OK else {}, stamp))

    gone = sorted(set(stored) - set(group_titles(titles)))
    for key in gone:
        prior = repo.get(key) if repo else None
        lines.append(Line(prior.display_title if prior else key, "remove", prior.status if prior else None, prior.reason if prior else None))

    if not dry and repo is not None:
        for rec in writes:
            try:
                repo.upsert(rec)
            except Exception:  # noqa: BLE001 - one row's write failing must not stop the others
                failed += 1
                log.warning("a row could not be written")
        for key in touches:  # "last checked": the file is unchanged, only fetched_at moves
            prior = repo.get(key)
            if prior is not None:
                repo.upsert(RoleContextRecord(key, prior.display_title, prior.source_item_id, prior.source_etag, prior.source_modified, prior.status, prior.reason, prior.sections, stamp))
        repo.delete(gone)

    print("DRY RUN: nothing is written." if dry else "Changes:", file=out)
    for line in sorted(lines, key=lambda x: (x.title.casefold(), x.action)):
        print(_fmt(line), file=out)
    counts: dict[str, int] = {}
    for line in lines:
        counts[line.action] = counts.get(line.action, 0) + 1
    summary = _tidy({a: counts.get(a, 0) for a in ("add", "update", "unchanged", "ambiguous", "remove", "failed")})
    print(f"refresh_content: {'would change' if dry else 'done'}: {summary}.", file=out)
    log.info("refresh_content %s: %s", "dry-run" if dry else "done", summary)
    return PARTIAL_EXIT if failed else OK_EXIT


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore"):  # their INFO lines carry full URLs (download links); keep them out of the log
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
