"""The role_contexts repository (SQLAlchemy Core; the upsert is the dialect hook's). The refresh job writes; the web session reads."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from ..db import role_contexts as t
from ..dialects import dialect_for
from .model import SECTION_KEYS, RoleContextRecord

_CHUNK = 500


def _values(rec: RoleContextRecord) -> dict:
    return {
        "display_title": rec.display_title,
        "source_item_id": rec.source_item_id,
        "source_etag": rec.source_etag,
        "source_modified": rec.source_modified,
        "status": rec.status,
        "reason": rec.reason,
        "fetched_at": rec.fetched_at,
        **{f"section_{k}": rec.sections.get(k) or None for k in SECTION_KEYS},
    }


def _record(row) -> RoleContextRecord:
    return RoleContextRecord(
        normalised_title=row.normalised_title,
        display_title=row.display_title,
        source_item_id=row.source_item_id,
        source_etag=row.source_etag,
        source_modified=row.source_modified,
        status=row.status,
        reason=row.reason,
        sections={k: getattr(row, f"section_{k}") for k in SECTION_KEYS if getattr(row, f"section_{k}")},
        fetched_at=row.fetched_at,
    )


class RoleContextRepo:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def upsert(self, rec: RoleContextRecord) -> None:
        """Insert or replace the row for rec.normalised_title. Idempotent."""
        with self._engine.begin() as conn:
            dialect_for(conn).upsert(conn, t, ["normalised_title"], {"normalised_title": rec.normalised_title, **_values(rec)})

    def get(self, key: str) -> RoleContextRecord | None:
        with self._engine.connect() as conn:
            row = conn.execute(select(t).where(t.c.normalised_title == key)).first()
        return _record(row) if row else None

    def all(self) -> list[RoleContextRecord]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t).order_by(t.c.normalised_title)).all()
        return [_record(r) for r in rows]

    def state(self) -> dict[str, tuple[str, str]]:
        """key -> (source_item_id, source_etag): what the job compares against the library listing."""
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.c.normalised_title, t.c.source_item_id, t.c.source_etag)).all()
        return {r.normalised_title: (r.source_item_id, r.source_etag) for r in rows}

    def delete(self, keys: Iterable[str]) -> int:
        """Remove the rows for these keys; returns how many existed."""
        keys = list(dict.fromkeys(keys))
        removed = 0
        with self._engine.begin() as conn:
            for i in range(0, len(keys), _CHUNK):
                removed += conn.execute(delete(t).where(t.c.normalised_title.in_(keys[i : i + _CHUNK]))).rowcount
        return removed
