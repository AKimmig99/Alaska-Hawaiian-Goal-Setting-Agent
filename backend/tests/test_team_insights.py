"""The heatmap's arithmetic and suppression, plus the three demo teams pinned exactly.

The privacy tests attack the release the way someone who has read insights.py would: for every
possible world (every count from 0 to each group's size), re-run the real release, keep the worlds
that publish the same row, and require every hidden cell to take at least two values among them."""

import itertools
import random

from app.coach.reference import PLAN_YEAR
import sf_mock
from app.team.insights import MIN_PEOPLE, ColumnIn, build_heatmap, focus_summary, release_row, share_percent
from app.team.themes import THEME_IDS, themes_for


def col(cid: str, *people: set[str]) -> ColumnIn:
    return ColumnIn(cid, cid.title(), tuple((f"{cid}-{i}", frozenset(t)) for i, t in enumerate(people)))


def whole_of(*groups: ColumnIn) -> ColumnIn:
    return ColumnIn("all", "Whole team", tuple(p for g in groups for p in g.people))


def cells(heatmap: dict, theme_id: str) -> list[dict]:
    return next(r["cells"] for r in heatmap["rows"] if r["theme"]["id"] == theme_id)


def test_share_rounds_half_up():
    assert [share_percent(*a) for a in ((1, 3), (2, 3), (1, 8), (0, 5), (5, 5))] == [33, 67, 13, 0, 100]


def visible(cell: dict) -> tuple[int, int] | bool:
    return True if cell["hidden"] else (cell["people"], cell["share"])


def test_group_columns_under_five_people_are_hidden_whole():
    small = col("small", *[{"interpersonal"}] * 4)
    ok = col("ok", *[{"interpersonal"}] * 5)
    h = build_heatmap(whole_of(small, ok), [small, ok])
    assert [c["hidden"] for c in h["columns"]] == [None, "group-too-small", None]
    assert h["columns"][1]["people"] is None


def test_hidden_cells_carry_one_marker_whatever_the_reason():
    g = col("g", *([{"interpersonal"}] * 4 + [{"operational"}] * 5 + [set()]))
    h = build_heatmap(whole_of(g), [g])
    for row in h["rows"]:
        for c in row["cells"]:
            assert c["hidden"] in (True, False)
            if c["hidden"]:
                assert c["people"] is None and c["share"] is None
    assert cells(h, "interpersonal")[1]["hidden"] is True
    assert cells(h, "operational")[1] == {"columnId": "g", "people": 5, "share": 50, "hidden": False}


def test_zero_is_shown_in_a_row_with_nothing_hidden_and_hidden_in_a_row_with_something_hidden():
    a = col("a", *([{"interpersonal"}] * 3 + [set()] * 3))
    b = col("b", *([set()] * 6))
    c = col("c", *([{"interpersonal"}] * 5 + [set()]))
    row = cells(build_heatmap(whole_of(a, b, c), [a, b, c]), "interpersonal")
    assert row[2]["hidden"] is True  # b's zero would narrow a's hidden range
    row = cells(build_heatmap(whole_of(a, b, c), [a, b, c]), "ai-data")
    assert [x["hidden"] for x in row] == [False] * 4


def test_a_person_with_several_goals_in_one_theme_counts_once():
    g = col("g", *[{"interpersonal"}] * 5)
    assert cells(build_heatmap(whole_of(g), [g]), "interpersonal")[0]["people"] == 5


def test_one_hidden_group_cell_forces_more_so_nothing_can_be_subtracted():
    a = col("a", *[{"interpersonal"}] * 5)
    b = col("b", *([{"interpersonal"}] * 4 + [set()] * 2))
    row = cells(build_heatmap(whole_of(a, b), [a, b]), "interpersonal")
    assert sum(1 for c in row if c["hidden"]) >= 2


def test_the_next_cell_hidden_is_the_smallest_count_then_smaller_group_then_later_column():
    a = col("a", *([{"interpersonal"}] * 6))
    b = col("b", *([{"interpersonal"}] * 5 + [set()]))
    c = col("c", *([{"interpersonal"}] * 5))
    d = col("d", *([{"interpersonal"}] * 2 + [set()] * 3))
    row = cells(build_heatmap(whole_of(a, b, c, d), [a, b, c, d]), "interpersonal")
    # b and c tie on 5; c is the smaller group.
    assert [x["hidden"] for x in row] == [False, False, False, True, True]


def _published_row(row: list[dict]) -> tuple:
    return tuple(None if c["hidden"] else c["people"] for c in row)


def _world_heatmap(sizes: list[int], counts: tuple[int, ...]) -> dict:
    groups = [col(f"g{i}", *([{"interpersonal"}] * n + [set()] * (s - n))) for i, (s, n) in enumerate(zip(sizes, counts))]
    return build_heatmap(whole_of(*groups), groups)


def _assert_row_not_inferable(published: tuple, sizes: list[int], release) -> None:
    """`release(counts)` is the real release for one row; `published` is what it showed."""
    feasible: list[set[int]] = [set() for _ in published]
    for world in itertools.product(*(range(s + 1) for s in sizes)):
        if release(world) != published:
            continue
        for i, v in enumerate((sum(world), *world)):
            feasible[i].add(v)
    for i, value in enumerate(published):
        if value is None:
            assert len(feasible[i]) >= 2, (published, sizes, i, feasible[i])


def _assert_nothing_inferable(h: dict, sizes: list[int]) -> None:
    """Every row of a real heatmap, attacked through build_heatmap itself."""
    for row in h["rows"]:
        published = _published_row(row["cells"])
        _assert_row_not_inferable(
            published, sizes, lambda w: _published_row(cells(_world_heatmap(sizes, w), "interpersonal"))
        )


def test_the_verifiers_counterexamples_no_longer_leak():
    for sizes, counts in (([6, 5, 2], (4, 4, 2)), ([2, 5, 6], (2, 5, 4)), ([6, 8], (4, 8))):
        published = _published_row(cells(_world_heatmap(sizes, counts), "interpersonal"))
        assert any(v is None for v in published[1:]), (sizes, counts)
        _assert_row_not_inferable(published, sizes, lambda w, s=sizes: _published_row(cells(_world_heatmap(s, w), "interpersonal")))


def test_no_hidden_cell_can_be_worked_out_by_someone_who_knows_the_rules():
    rng = random.Random(7)
    checked = 0
    while checked < 2000:
        sizes = tuple(rng.randint(1, 9) for _ in range(rng.choice((1, 2, 2, 3, 3))))
        if sum(sizes) < MIN_PEOPLE:
            continue
        counts = tuple(rng.randint(0, s) for s in sizes)
        published = release_row(counts, sizes)
        _assert_row_not_inferable(published, list(sizes), lambda w, s=sizes: release_row(w, s))
        checked += 1


def test_build_heatmap_publishes_exactly_the_row_release():
    rng = random.Random(11)
    for _ in range(200):
        sizes = [rng.randint(1, 9) for _ in range(rng.randint(1, 3))]
        if sum(sizes) < MIN_PEOPLE:
            continue
        counts = tuple(rng.randint(0, s) for s in sizes)
        assert _published_row(cells(_world_heatmap(sizes, counts), "interpersonal")) == release_row(counts, tuple(sizes))


def test_a_whole_team_under_five_is_too_small_to_show():
    g = col("g", *[{"interpersonal"}] * (MIN_PEOPLE - 1))
    h = build_heatmap(whole_of(g), [g])
    assert h == {"minPeople": MIN_PEOPLE, "tooSmall": True, "columns": [], "rows": [], "focus": []}


def test_focus_summary_takes_at_most_two_themes_at_or_over_half():
    g = col("g", *([{"interpersonal", "operational", "role-craft"}] * 5 + [{"leadership"}] * 5))
    h = build_heatmap(whole_of(g), [g])
    assert [f["themeId"] for f in h["focus"]] == ["role-craft", "interpersonal"]  # tie at 50%: taxonomy order
    assert focus_summary({"tooSmall": True}) == []


def _demo(manager: str) -> dict:
    cr = sf_mock.career_runway(manager)  # read as the leader, as the app does
    team = sf_mock.directory(manager).team_for(manager)
    assert team is not None
    people = []
    for m in team.members:
        goals = [g for g in cr.current_goals_for(m.ref) if g.plan_year == PLAN_YEAR]
        people.append((m, frozenset(t for g in goals for t in themes_for(g.ref))))
    whole = ColumnIn("all", "Whole team", tuple((m.ref, t) for m, t in people))
    groups = [ColumnIn(g.id, g.label, tuple((m.ref, t) for m, t in people if m.group_id == g.id)) for g in team.groups]
    return build_heatmap(whole, groups)


def _table(h: dict) -> dict[str, list]:
    return {r["theme"]["id"]: ["hidden" if c["hidden"] else (c["people"], c["share"]) for c in r["cells"]] for r in h["rows"]}


def test_leandros_team_is_pinned():
    h = _demo("leandro")
    # One 6-person group: the other groups are under five, so a single visible column plus the whole team.
    assert [(c["label"], c["people"]) for c in h["columns"]] == [("Whole team", 6), ("HR business partnering", 6)]
    x = "hidden"
    assert _table(h) == {
        "ai-data": [x, x],
        "role-craft": [x, x],
        "interpersonal": [(5, 83), (5, 83)],
        "leadership": [x, x],
        "operational": [(6, 100), (6, 100)],
        "personal-growth": [(0, 0), (0, 0)],
    }
    assert [f["themeId"] for f in h["focus"]] == ["operational", "interpersonal"]
    _assert_nothing_inferable(h, [6])


def test_rafaels_team_is_pinned():
    h = _demo("rafael")
    assert [(c["label"], c["people"]) for c in h["columns"]] == [("Whole team", 6), ("Sales team", 6)]
    x = "hidden"
    assert _table(h) == {
        "ai-data": [x, x],
        "role-craft": [x, x],
        "interpersonal": [x, x],
        "leadership": [x, x],
        "operational": [(6, 100), (6, 100)],
        "personal-growth": [x, x],
    }
    assert [f["themeId"] for f in h["focus"]] == ["operational"]
    _assert_nothing_inferable(h, [6])


def test_kens_team_is_pinned():
    h = _demo("ken")
    assert [(c["label"], c["people"], c["hidden"]) for c in h["columns"]] == [
        ("Whole team", 13, None),
        ("Ingestion & streaming", 6, None),
        ("Warehouse & modelling", 5, None),
        ("Data quality", None, "group-too-small"),
    ]
    x = "hidden"
    assert _table(h) == {
        "ai-data": [(11, 85), (5, 83), x, x],
        "role-craft": [x, x, x, x],
        "interpersonal": [(5, 38), x, x, x],
        "leadership": [x, x, x, x],
        "operational": [(7, 54), x, x, x],
        "personal-growth": [x, x, x, x],
    }
    assert [f["themeId"] for f in h["focus"]] == ["ai-data", "operational"]
    _assert_nothing_inferable(h, [6, 5, 2])


def test_every_theme_has_a_row_for_every_team():
    for manager in ("ken", "leandro", "rafael"):
        assert [r["theme"]["id"] for r in _demo(manager)["rows"]] == list(THEME_IDS)
