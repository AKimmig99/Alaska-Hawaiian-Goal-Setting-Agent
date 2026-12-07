"""The JD cleaner: a .docx in, allow-listed plain-text sections out, or a rejection. Fail closed.

Reads the package itself (zipfile + lxml): `word/document.xml` body only, accepted text only (no tracked
deletions, hidden runs, comments, headers, footers, notes, text boxes, field instructions). Keeps only the
sections under allow-listed headings (headings.yaml); rejects the whole JD, with a category and never the
matched text, when the kept text mentions pay. No I/O besides reading the config file; never logs or raises
with document content.
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from lxml import etree

from .model import NO_HEADINGS, OK, REJECTED, SECTION_KEYS, CleanResult
from .titles import normalise_title

DEFAULT_HEADINGS_FILE = Path(__file__).with_name("headings.yaml")
_MAX_PART_BYTES = 20 * 1024 * 1024
_SHORT_HEADING = 80  # a bold-only paragraph up to this many characters is a heading

# ---- config -------------------------------------------------------------------------------------------


class _UniqueKeyLoader(yaml.SafeLoader):
    """safe_load that refuses a mapping key listed twice."""


def _construct_unique(loader: _UniqueKeyLoader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            if key in seen:
                raise ValueError(f"duplicate key {key!r}")
            seen.add(key)
        except TypeError:
            raise ValueError("unusable key") from None
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.construct_mapping = _construct_unique  # type: ignore[method-assign]


def load_yaml_unique(path: Path) -> object:
    """yaml.safe_load of a config file; a duplicate key or a syntax error is a ValueError naming the file."""
    try:
        with open(path, encoding="utf-8") as fh:
            return yaml.load(fh, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
    except ValueError as exc:
        raise ValueError(f"{Path(path).name}: {exc}") from None
    except yaml.YAMLError:
        raise ValueError(f"{Path(path).name}: not valid YAML") from None


@dataclass(frozen=True)
class CleanerConfig:
    max_section_chars: int
    headings: dict[str, frozenset[str]]  # section key -> normalised synonyms


def load_cleaner_config(path: str | Path | None = None) -> CleanerConfig:
    p = Path(path) if path is not None else DEFAULT_HEADINGS_FILE
    name = p.name
    raw = load_yaml_unique(p)
    if not isinstance(raw, dict):
        raise ValueError(f"{name}: expected a mapping")
    for key in raw:
        if key not in ("max_section_chars", "headings"):
            raise ValueError(f"{name}: unknown key {key!r}")
    max_chars = raw.get("max_section_chars", 1500)
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
        raise ValueError(f"{name}: max_section_chars must be a positive integer")
    heads = raw.get("headings")
    if not isinstance(heads, dict):
        raise ValueError(f"{name}: headings must be a mapping")
    out: dict[str, frozenset[str]] = {}
    owner: dict[str, str] = {}
    for key, synonyms in heads.items():
        if key not in SECTION_KEYS:
            raise ValueError(f"{name}: unknown section {key!r}")
        if not isinstance(synonyms, list) or not all(isinstance(s, str) for s in synonyms):
            raise ValueError(f"{name}: {key} must be a list of strings")
        norm = {normalise_title(s) for s in synonyms} - {""}
        for s in norm:
            if s in owner and owner[s] != key:
                raise ValueError(f"{name}: a synonym is listed under both {owner[s]} and {key}")
            owner[s] = key
        out[key] = frozenset(norm)
    for key in SECTION_KEYS:
        if not out.get(key):
            raise ValueError(f"{name}: section {key!r} needs at least one heading")
    return CleanerConfig(max_section_chars=max_chars, headings=out)


@lru_cache(maxsize=1)
def _default_config() -> CleanerConfig:
    return load_cleaner_config()


# ---- pay checks ---------------------------------------------------------------------------------------

_CODES = re.compile(
    r"\b(?:usd|eur|gbp|cad|aud|nzd|chf|jpy|cny|rmb|inr|sek|nok|dkk|mxn|brl|hkd|sgd|zar|dollars?|euros?)\b"
)
_N = r"(\d[\d,.]*\d|\d)"
_RANGE = re.compile(rf"(?<![\d,.]){_N}(\s?k\b)?\s*(?:[-–—−/|]|\bto\b|\band\b)\s*{_N}(\s?k\b)?")
_THOUSANDS = re.compile(r"\d{1,3}(?:[,.]\d{3})+")
# A standalone figure with a thousands separator ("92,500"), or a "k" amount ("95k", "1.5 k"): a pay figure in any sentence.
_FIGURE = re.compile(r"(?<![\d,.])\d{1,3}(?:[,.]\d{3})+(?![\d])|(?<![\w.])\d+(?:\.\d+)?\s?k\b")
_PER_PERIOD = re.compile(
    r"\bper\s+(?:hour|annum|year|month)\b|\bhourly\b|\bannual(?:ly)?\b|\bmonthly\b|/\s?(?:hr|hour|yr|year|mo|month)\b"
)
# Words that talk about pay however no number is given. False rejects are fine: they fall back to the role-family vocabulary.
_PAY_TERMS = re.compile(
    r"\b(?:pay|wages?|commissions?|incentives?|equity|stocks?|ote|stipends?|allowances?|benefits?)\b|\b401\s?\(?k\)?"
)
# Checked in this order: when several apply, the first is the reason.
_WORDS = (
    ("salary", re.compile(r"\b(?:salary|salaries)\b")),
    ("compensation", re.compile(r"\bcompensation\b")),
    ("bonus", re.compile(r"\b(?:bonus|bonuses)\b")),
    ("grade", re.compile(r"\bgrades?\b")),
    ("band", re.compile(r"\bbands?\b")),
)


def _has_range(text: str) -> bool:
    for m in _RANGE.finditer(text):
        a, ak, b, bk = m.groups()
        if ak or bk or _THOUSANDS.fullmatch(a) or _THOUSANDS.fullmatch(b):
            return True
    return False


def _reject_reason(text: str) -> str | None:
    """A category from model.REASONS, or None. `text` is plain; checked NFKC-folded."""
    t = unicodedata.normalize("NFKC", text).casefold()
    if any(unicodedata.category(c) == "Sc" or c == "¤" for c in t) or _CODES.search(t):
        return "currency"
    if _has_range(t):
        return "number_range"
    if _FIGURE.search(t):
        return "figure"
    if _PER_PERIOD.search(t):
        return "per_period"
    for reason, pattern in _WORDS:
        if pattern.search(t):
            return reason
    if _PAY_TERMS.search(t):
        return "pay_terms"
    return None


# ---- docx reading -------------------------------------------------------------------------------------

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def _q(tag: str) -> str:
    return f"{{{_W}}}{tag}"


_P, _R, _T, _TBL, _TR, _TC = (_q(x) for x in ("p", "r", "t", "tbl", "tr", "tc"))
_BLOCK_CONTAINERS = {_q("sdt"), _q("sdtContent"), _q("customXml")}
_INLINE_CONTAINERS = {_q("ins"), _q("moveTo"), _q("hyperlink"), _q("smartTag"), _q("sdt"), _q("sdtContent"),
                      _q("fldSimple"), _q("customXml")}
_FALSE = {"0", "false", "off"}


def _flag(rpr, tag: str) -> bool:
    el = rpr.find(_q(tag)) if rpr is not None else None
    return el is not None and el.get(_q("val"), "true").lower() not in _FALSE


def _segments(el, out: list[tuple[str, bool]]) -> None:
    """Accepted text of an inline container, as (text, bold) pieces. Deletions, hidden runs, text boxes,
    drawings, objects and field instructions are never entered."""
    for ch in el:
        tag = ch.tag
        if tag == _R:
            rpr = ch.find(_q("rPr"))
            if _flag(rpr, "vanish") or _flag(rpr, "specVanish"):
                continue
            bold = _flag(rpr, "b")
            for part in ch:
                if part.tag == _T:
                    out.append((part.text or "", bold))
                elif part.tag in (_q("tab"), _q("br"), _q("cr")):
                    out.append((" ", bold))
                elif part.tag == _q("noBreakHyphen"):
                    out.append(("-", bold))
        elif tag in _INLINE_CONTAINERS:
            _segments(ch, out)


def _plain(s: str) -> str:
    """Plain text: whitespace collapsed; control, bidi and zero-width characters removed."""
    out = []
    for c in s:
        cat = unicodedata.category(c)
        if c.isspace() or cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat != "Cf":
            out.append(c)
    return " ".join("".join(out).split())


def _paragraphs(el) -> list:
    """The w:p elements under a block container, in order, never entering runs (so never text boxes)."""
    found = []
    for ch in el:
        if ch.tag == _P:
            found.append(ch)
        elif ch.tag in (_TBL, _TR, _TC) or ch.tag in _BLOCK_CONTAINERS:
            found.extend(_paragraphs(ch))
    return found


def _style_names(zf: zipfile.ZipFile, parser) -> dict[str, str]:
    try:
        info = zf.getinfo("word/styles.xml")
    except KeyError:
        return {}
    if info.file_size > _MAX_PART_BYTES:
        return {}
    try:
        root = etree.fromstring(zf.read(info), parser)
    except etree.XMLSyntaxError:
        return {}
    names = {}
    for st in root.iter(_q("style")):
        n = st.find(_q("name"))
        names[st.get(_q("styleId"), "")] = (n.get(_q("val")) if n is not None else "") or ""
    return names


def _is_heading_style(p, styles: dict[str, str]) -> bool:
    ppr = p.find(_q("pPr"))
    ps = ppr.find(_q("pStyle")) if ppr is not None else None
    if ps is None:
        return False
    sid = ps.get(_q("val"), "")
    return any(x.lower().startswith(("heading", "title")) for x in (sid, styles.get(sid, "")))


def _truncate(text: str, limit: int) -> str:
    """Cut at a word boundary (space or newline); a single word longer than the limit is cut hard."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace():
        i = max(cut.rfind(" "), cut.rfind("\n"))
        if i > 0:
            cut = cut[:i]
    return cut.rstrip()


def _read_body(data: bytes):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > _MAX_PART_BYTES:
            raise ValueError("too large")
        root = etree.fromstring(zf.read(info), parser)
        styles = _style_names(zf, parser)
    body = root.find(_q("body"))
    if body is None:
        raise ValueError("no body")
    return body, styles


def clean_docx(data: bytes, cfg: CleanerConfig | None = None) -> CleanResult:
    cfg = cfg or _default_config()
    try:
        body, styles = _read_body(data)
        lines: list[tuple[str, str | None]] = []  # (text, section key) in order; key None = dropped
        headings_seen = False
        current: str | None = None
        for el in _block_items(body):
            if isinstance(el, str):  # a table row
                if el and current:
                    lines.append((el, current))
                continue
            segs: list[tuple[str, bool]] = []
            _segments(el, segs)
            text = _plain("".join(s for s, _ in segs))
            if not text:
                continue
            bold_only = all(b for s, b in segs if s.strip())
            if _is_heading_style(el, styles) or (bold_only and len(text) <= _SHORT_HEADING):
                norm = re.sub(r"^\d+\s+", "", normalise_title(text))
                current = next((k for k in SECTION_KEYS if norm in cfg.headings[k]), None)
                if current:
                    headings_seen = True
                    lines.append((text, "#" + current))
                continue
            if current:
                lines.append((text, current))
    except Exception:  # noqa: BLE001 - fail closed; the message could carry content, so none is kept
        return CleanResult(status=REJECTED, reason="unreadable")

    if not headings_seen:
        return CleanResult(status=NO_HEADINGS, reason="no_headings")
    kept = "\n".join(text for text, _ in lines)
    reason = _reject_reason(kept)
    if reason:
        return CleanResult(status=REJECTED, reason=reason)
    sections = {}
    for key in SECTION_KEYS:
        text = "\n".join(t for t, k in lines if k == key)
        if text:
            sections[key] = _truncate(text, cfg.max_section_chars)
    if not sections:
        return CleanResult(status=REJECTED, reason="empty")
    return CleanResult(status=OK, sections=sections)


def _block_items(body):
    """Body paragraphs (elements) and table rows (one string per row, cells joined with ' | '), in order.
    Only body-level paragraphs can be headings; table text is kept text or nothing."""
    for ch in body:
        if ch.tag == _P:
            yield ch
        elif ch.tag in _BLOCK_CONTAINERS:
            yield from _block_items(ch)
        elif ch.tag == _TBL:
            for tr in ch.iter(_TR):
                cells = []
                for tc in tr.findall(_TC):
                    parts = []
                    for p in _paragraphs(tc):
                        segs: list[tuple[str, bool]] = []
                        _segments(p, segs)
                        parts.append(_plain("".join(s for s, _ in segs)))
                    cells.append(" ".join(x for x in parts if x))
                yield " | ".join(c for c in cells if c)
