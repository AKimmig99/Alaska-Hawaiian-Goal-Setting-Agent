"""match_role and aliases.yaml. Offline."""

from __future__ import annotations

import pytest

from conftest import migrated_engine
from app.rolecontext.matching import Match, load_aliases, match_role
from app.rolecontext.mock_seed import seed_mock_role_contexts
from app.rolecontext.model import MATCH_OUTCOMES, UNMATCHED_REASONS, RoleContextRecord
from app.rolecontext.store import RoleContextRepo


def rec(key, status="ok", reason=None):
    return RoleContextRecord(
        normalised_title=key, display_title=key.title(), source_item_id="i", source_etag="e", source_modified=None,
        status=status, reason=reason, sections={"summary": "S"} if status == "ok" else {}, fetched_at="2026-12-01T10:00:00Z",
    )


@pytest.fixture
def repo():
    r = RoleContextRepo(migrated_engine("sqlite://"))
    for x in (rec("data engineer"), rec("sales account manager"), rec("program manager", "ambiguous", "duplicate_title"),
              rec("pricing analyst", "rejected", "salary"), rec("operations notes", "no_headings", "no_headings")):
        r.upsert(x)
    return r


ALIASES = {"cargo account manager": "sales account manager", "ghost title": "no such jd"}


def test_exact_match_ignores_case_and_punctuation(repo):
    m = match_role("  Data-Engineer ", repo, ALIASES)
    assert (m.outcome, m.via, m.reason) == ("matched", "exact", None) and m.record.normalised_title == "data engineer"


def test_alias_match(repo):
    m = match_role("Cargo Account Manager", repo, ALIASES)
    assert (m.outcome, m.via) == ("matched", "alias") and m.record.normalised_title == "sales account manager"


def test_exact_beats_alias(repo):
    m = match_role("Data Engineer", repo, {"data engineer": "sales account manager"})
    assert m.via == "exact" and m.record.normalised_title == "data engineer"


@pytest.mark.parametrize("title", [None, "", "  ", "---"])
def test_no_title(repo, title):
    assert match_role(title, repo, ALIASES) == Match("unmatched", None, None, "no_title")


def test_no_match_including_alias_to_a_missing_jd(repo):
    assert match_role("Pilot", repo, ALIASES).reason == "no_match"
    assert match_role("Ghost Title", repo, ALIASES).reason == "no_match"


def test_ambiguous_and_unusable(repo):
    assert match_role("Program Manager", repo, ALIASES) == Match("unmatched", None, None, "ambiguous")
    assert match_role("Pricing Analyst", repo, ALIASES).reason == "unusable"
    assert match_role("Operations Notes", repo, ALIASES).reason == "unusable"


def test_outcomes_are_contract_values(repo):
    for t in ("Data Engineer", "Pilot", None, "Program Manager", "Pricing Analyst"):
        m = match_role(t, repo, ALIASES)
        assert m.outcome in MATCH_OUTCOMES
        assert (m.reason is None) == (m.outcome == "matched") and (m.reason is None or m.reason in UNMATCHED_REASONS)


def test_shipped_aliases_file_and_persona_titles_match_the_mock_seed():
    engine = migrated_engine("sqlite://")
    seed_mock_role_contexts(engine)
    repo, aliases = RoleContextRepo(engine), load_aliases()
    assert aliases == {"cargo account manager": "sales account manager"}
    for title, via in (("Data Engineer", "exact"), ("HR Business Partner", "exact"), ("Cargo Account Manager", "alias")):
        m = match_role(title, repo, aliases)
        assert (m.outcome, m.via) == ("matched", via), title


def _file(tmp_path, text):
    p = tmp_path / "aliases.yaml"
    p.write_text(text)
    return p


def test_alias_file_normalises_both_sides(tmp_path):
    assert load_aliases(_file(tmp_path, "aliases:\n  'Cargo  Account-Manager': 'Sales Account Manager'\n")) == {
        "cargo account manager": "sales account manager"
    }
    assert load_aliases(_file(tmp_path, "# nothing yet\naliases:\n")) == {}
    assert load_aliases(_file(tmp_path, "")) == {}


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("aliases:\n  a b: c d\n  a b: e f\n", "a b"),
        ("aliases:\n  A B: c d\n  a-b: e f\n", "a-b"),
        ("aliases:\n  a b: c d\n  c d: e f\n", "a b"),
        ("aliases:\n  a b: a b\n", "a b"),
        ("aliasez:\n  a b: c d\n", "aliasez"),
        ("aliases:\n  a b: [c]\n", "a b"),
        ("aliases: [x]\n", "aliases"),
        ("aliases:\n  a b: '--'\n", "a b"),
        ("- x\n", "mapping"),
        ("aliases: {unclosed\n", "not valid YAML"),
    ],
)
def test_alias_file_errors_name_file_and_key(tmp_path, text, fragment):
    with pytest.raises(ValueError) as e:
        load_aliases(_file(tmp_path, text))
    assert "aliases.yaml" in str(e.value) and fragment in str(e.value)
