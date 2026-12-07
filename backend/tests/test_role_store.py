"""role_contexts repository and the mock seed. In-memory SQLite, offline."""

from __future__ import annotations

import pytest

from conftest import migrated_engine
from app.rolecontext.jd_fixtures import JD_FIXTURES
from app.rolecontext.mock_seed import seed_mock_role_contexts
from app.rolecontext.model import RoleContextRecord
from app.rolecontext.store import RoleContextRepo


@pytest.fixture
def engine():
    return migrated_engine("sqlite://")


def rec(key="data engineer", etag="e1", item="i1", **kw):
    base = dict(
        normalised_title=key, display_title="Data Engineer", source_item_id=item, source_etag=etag,
        source_modified="2026-11-18T09:00:00Z", status="ok", reason=None,
        sections={"summary": "S", "responsibilities": "R", "skills": "K"}, fetched_at="2026-12-01T10:00:00Z",
    )
    base.update(kw)
    return RoleContextRecord(**base)


def test_upsert_get_roundtrip_and_idempotent(engine):
    repo = RoleContextRepo(engine)
    assert repo.get("data engineer") is None and repo.all() == [] and repo.state() == {}
    repo.upsert(rec())
    repo.upsert(rec())
    assert repo.get("data engineer") == rec()
    assert len(repo.all()) == 1


def test_upsert_replaces_by_normalised_title(engine):
    repo = RoleContextRepo(engine)
    repo.upsert(rec())
    repo.upsert(rec(etag="e2", item="i2", status="rejected", reason="salary", sections={}))
    got = repo.get("data engineer")
    assert (got.source_etag, got.source_item_id, got.status, got.reason, got.sections) == ("e2", "i2", "rejected", "salary", {})


def test_partial_sections_and_null_modified_roundtrip(engine):
    repo = RoleContextRepo(engine)
    r = rec(sections={"skills": "K"}, source_modified=None)
    repo.upsert(r)
    assert repo.get("data engineer") == r


def test_all_is_ordered_and_state_maps_item_and_etag(engine):
    repo = RoleContextRepo(engine)
    repo.upsert(rec("b role", item="2", etag="eb"))
    repo.upsert(rec("a role", item="1", etag="ea"))
    assert [r.normalised_title for r in repo.all()] == ["a role", "b role"]
    assert repo.state() == {"a role": ("1", "ea"), "b role": ("2", "eb")}


def test_delete_counts_existing_rows_only(engine):
    repo = RoleContextRepo(engine)
    for k in ("a", "b", "c"):
        repo.upsert(rec(k))
    assert repo.delete(["a", "c", "zzz", "a"]) == 2
    assert repo.delete([]) == 0
    assert list(repo.state()) == ["b"]
    assert repo.delete(iter(["b"])) == 1


def test_delete_many_keys_at_once(engine):
    repo = RoleContextRepo(engine)
    keys = [f"role {i}" for i in range(1200)]
    for k in keys[:3]:
        repo.upsert(rec(k))
    assert repo.delete(keys) == 3


def test_mock_seed_seeds_once_through_the_cleaner(engine):
    n = seed_mock_role_contexts(engine)
    repo = RoleContextRepo(engine)
    rows = {r.normalised_title: r for r in repo.all()}
    assert n == len(rows) == len(JD_FIXTURES) - 2  # two collisions collapse into one row each
    assert seed_mock_role_contexts(engine) == 0
    assert len(repo.all()) == n

    de = rows["data engineer"]
    assert de.status == "ok" and de.source_etag == "mock-etag-1" and de.source_modified == "2026-11-18T09:00:00Z"
    assert de.source_item_id.startswith("mock-item-") and set(de.sections) == {"summary", "responsibilities", "skills"}
    for key in ("program manager", "senior analyst"):
        assert (rows[key].status, rows[key].reason, rows[key].sections) == ("ambiguous", "duplicate_title", {})
    assert (rows["pricing analyst"].status, rows["pricing analyst"].reason) == ("rejected", "number_range")
    assert (rows["operations notes"].status, rows["operations notes"].reason) == ("no_headings", "no_headings")
    assert "total rewards" not in " ".join(" ".join(r.sections.values()) for r in rows.values()).lower()


def test_mock_seed_does_nothing_when_the_table_has_rows(engine):
    repo = RoleContextRepo(engine)
    repo.upsert(rec())
    assert seed_mock_role_contexts(engine) == 0
    assert list(repo.state()) == ["data engineer"]
