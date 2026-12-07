"""The shared records. The contract between the refresh job (writes), the cleaner, the store and the
web session (reads). Pure data: no I/O, no imports from the rest of the app."""

from __future__ import annotations

from dataclasses import dataclass, field

# What the cleaner keeps. Everything else in a JD is dropped (allow-list, fail closed).
SECTION_KEYS = ("summary", "responsibilities", "skills")

# role_contexts.status
OK, REJECTED, NO_HEADINGS, AMBIGUOUS = "ok", "rejected", "no_headings", "ambiguous"
STATUSES = (OK, REJECTED, NO_HEADINGS, AMBIGUOUS)

# role_contexts.reason: a CATEGORY, never the matched text. None when status is ok.
# rejected:     currency, number_range, figure (92,500 / 95k), per_period (annually, monthly, /hr), pay_terms (pay, wage, OTE, equity, benefits ...), grade, band, salary, bonus, compensation
# no_headings:  no_headings
# ambiguous:    duplicate_title (two library files normalise to the same title)
# either:       unreadable (not a valid .docx), empty (headings but no text under them)
REASONS = (
    "currency", "number_range", "figure", "per_period", "pay_terms", "grade", "band", "salary", "bonus", "compensation",
    "no_headings", "duplicate_title", "unreadable", "empty",
)

# What the model may see: the unmatched/match outcome categories (session start, export, UI).
MATCH_OUTCOMES = ("matched", "unmatched")
UNMATCHED_REASONS = ("no_title", "no_match", "ambiguous", "unusable")  # unusable = JD found but rejected / no_headings


@dataclass(frozen=True)
class CleanResult:
    """What the cleaner returns for one .docx. `sections` is non-empty only when status is ok:
    plain text, keyed by SECTION_KEYS, each capped. `reason` is a category from REASONS."""

    status: str
    reason: str | None = None
    sections: dict[str, str] = field(default_factory=dict, repr=False)  # content: never in a repr (G-12)


@dataclass(frozen=True)
class RoleContextRecord:
    """One row of role_contexts. Keyed by `normalised_title` (see titles.normalise_title)."""

    normalised_title: str
    display_title: str  # the JD file's title as written, minus the .docx extension
    source_item_id: str  # the drive item id
    source_etag: str  # the drive item's eTag: unchanged eTag means the file is not downloaded again
    source_modified: str | None  # the item's lastModifiedDateTime (ISO 8601), shown as the JD date
    status: str  # one of STATUSES
    reason: str | None  # one of REASONS, never matched text
    sections: dict[str, str] = field(repr=False)  # never in a repr (G-12); SECTION_KEYS -> cleaned text; {} unless status == ok
    fetched_at: str  # ISO 8601 UTC, when the job last checked this file


@dataclass(frozen=True)
class RoleContext:
    """What a session carries and the agent receives (input.schema.json `role_context`)."""

    job_title: str  # the person's SuccessFactors title, as read
    source_title: str  # the JD's display title
    source_version: str  # the JD date: YYYY-MM-DD from source_modified, else from fetched_at
    summary: str | None
    responsibilities: str | None
    skills: str | None


@dataclass(frozen=True)
class ExistingGoal:
    """One current-plan-year goal, through an explicit allow-list: name and short description only.
    Never state, % complete, ratings, comments, dates or achievement fields (CON23)."""

    name: str  # capped at 200 characters
    description: str | None  # capped at 400 characters
