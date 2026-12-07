"""Seed role_contexts with the synthetic fixtures for the mock demo (empty table only).

Same path as the refresh job: every fixture goes through clean_docx, and files whose titles collide
(titles.group_titles) become one ambiguous/duplicate_title row. Item ids and etag are synthetic."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.engine import Engine

from .clean import clean_docx
from .jd_fixtures import JD_FIXTURES
from .model import AMBIGUOUS, RoleContextRecord
from .store import RoleContextRepo
from .titles import group_titles, title_from_filename

MOCK_ETAG = "mock-etag-1"
MOCK_MODIFIED = "2026-11-18T09:00:00Z"


def seed_mock_role_contexts(engine: Engine) -> int:
    """Write one row per distinct normalised title; returns rows written (0 when the table already has rows)."""
    repo = RoleContextRepo(engine)
    if repo.state():
        return 0
    items = {f"mock-item-{n}": f for n, f in enumerate(JD_FIXTURES, start=1)}
    titles = {item_id: title_from_filename(f.filename) for item_id, f in items.items()}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = 0
    for key, ids in group_titles(titles).items():
        first = ids[0]
        common = dict(
            normalised_title=key, display_title=titles[first], source_item_id=first, source_etag=MOCK_ETAG,
            source_modified=MOCK_MODIFIED, fetched_at=now,
        )
        if len(ids) > 1:
            rec = RoleContextRecord(status=AMBIGUOUS, reason="duplicate_title", sections={}, **common)
        else:
            res = clean_docx(items[first].data)
            rec = RoleContextRecord(status=res.status, reason=res.reason, sections=dict(res.sections), **common)
        repo.upsert(rec)
        written += 1
    return written
