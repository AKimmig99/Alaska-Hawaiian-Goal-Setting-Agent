"""The evidence commands. Each takes an authenticated `Ctx` and adds steps and findings to its Evidence.

Rules (README "Safety"): shape, not values. Names, types, MaxLength, statuses, counts, hashed ids. Values
only for goals THIS run created. Writes only to the named test user's own goals, in the one configured plan,
tagged with the run marker. Nothing here ever makes a request that could fail authentication on purpose.

Everything about the real service's answers is our reading of SAP's docs: TODO(first real run) marks where
to adjust once a real response has been seen.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import parse_qsl, urlsplit

import httpx

from ..connectors.successfactors import odata
from ..connectors.successfactors.client import GOAL_SELECT, USER_SELECT, chain_select
from .common import FAIL, OK, SKIPPED, WARN, sf_error
from .config import PocConfig
from .evidence import Evidence
from .sfhttp import SfOData

Add = Callable[[str, str, str], object]
LLD05_DESCRIPTION, LLD05_MEASURE = 500, 1000  # LLD-05's limits (characters)
METADATA_CAP = 40_000_000
FILLER_ASCII = "abcdefghijklmnopqrstuvwxyz0123456789 "
FILLER_ACCENTED = "éàüñçøåîôê "  # every one is 2 bytes in UTF-8


@dataclass
class Ctx:
    cfg: PocConfig
    sf: SfOData
    ev: Evidence
    add: Add


def _jtype(v: object) -> str:
    return "null" if v is None else "bool" if isinstance(v, bool) else "number" if isinstance(v, (int, float)) else "string" if isinstance(v, str) else "array" if isinstance(v, list) else "object"


def _shape(entity: dict) -> dict[str, str]:
    return {k: _jtype(v) for k, v in entity.items() if k != "__metadata"}


def _rows(r: httpx.Response) -> list[dict] | None:
    try:
        return odata.results(r.json())
    except (ValueError, AttributeError):
        return None


def _entity(r: httpx.Response) -> dict | None:
    try:
        return odata.entity(r.json())
    except (ValueError, AttributeError):
        return None


def _user_filter(user: str) -> str:
    return f"userId eq {odata.quote(user)}"


# =====================================================================================================
# roundtrip (A-03)
# =====================================================================================================

def roundtrip(ctx: Ctx) -> None:
    """Authenticated round trip: the named test user's goals in the configured plans, the plan ids the tenant has."""
    cfg, sf, ev = ctx.cfg, ctx.sf, ctx.ev
    r = sf.request("GET", "/odata/v2/GoalPlanTemplate", params={"$format": "json", "$select": "id,name,startDate,dueDate"}, note="goal plan templates")
    rows = _rows(r) if r.is_success else None
    if rows is None:
        ctx.add("goal plans found", FAIL if not r.is_success else WARN, "refused: " + sf_error(r) if not r.is_success else "the reply wasn't an OData collection")
        found: list[int] = []
    else:
        found = sorted(int(x["id"]) for x in rows if str(x.get("id", "")).isdigit())
        ev.findings["Goal plan templates found (ids and names: configuration, not personal data)"] = [{"id": x.get("id"), "name": x.get("name")} for x in rows]
        missing = [p for p in cfg.plans if p not in found]
        ctx.add("goal plans found", WARN if missing else OK, f"{len(found)} plan(s): {', '.join(map(str, found))}" + (f"; configured plan(s) not among them: {', '.join(map(str, missing))}" if missing else ""))
    reads = []
    for plan in cfg.plans:
        g = sf.request("GET", f"/odata/v2/Goal_{plan}", params={"$format": "json", "$filter": _user_filter(cfg.user_id), "$select": "id,userId,lastModified"}, note="the test user's goals")
        grows = _rows(g) if g.is_success else None
        if grows is None:
            ctx.add(f"read goals, plan {plan}", FAIL, "refused: " + sf_error(g) if not g.is_success else "the reply wasn't an OData collection")
            reads.append({"plan": plan, "status": g.status_code, "count": None})
            continue
        # Other records: counts and hashed ids only. These are the test user's existing goals, not ones this run made.
        reads.append({"plan": plan, "status": g.status_code, "count": len(grows), "goal_ids": [ev.hid(x.get("id")) for x in grows], "fields_seen": sorted(_shape(grows[0])) if grows else []})
        ctx.add(f"read goals, plan {plan}", OK, f"{len(grows)} goal(s) for the test user")
    ev.findings["Test user's goals read (counts and hashed ids)"] = reads
    lim = ev.limitations()
    ctx.add("preview limitations", OK if lim else WARN, ", ".join(f"{k}={v}" for k, v in sorted(lim.items())) or "no rate-limit, retry or version headers seen (TODO(first real run): note the 50/min Goal_ budget if a 429 appears)")
    if any(c.status == 429 for c in ev.calls):
        ctx.add("rate limit hit", WARN, "a 429 was seen: see the calls table")


# =====================================================================================================
# read-surface (A-04)
# =====================================================================================================

GUIDE_GOAL = GOAL_SELECT.split(",")
GUIDE_USER = USER_SELECT.split(",")


def _metadata(sf: SfOData) -> tuple[httpx.Response, ET.Element | None]:
    r = sf.request("GET", "/odata/v2/$metadata", headers={"Accept": "application/xml"}, note="$metadata (TODO(first real run): confirm this is the right URL and not Goal_<plan>/$metadata)")
    if not r.is_success or len(r.content) > METADATA_CAP:
        return r, None
    try:
        return r, ET.fromstring(r.content)
    except ET.ParseError:
        return r, None


def _entity_props(root: ET.Element, name: str) -> dict[str, dict] | None:
    for et in root.iter():
        if et.tag.split("}")[-1] == "EntityType" and et.get("Name") == name:
            return {p.get("Name", ""): {"type": p.get("Type"), "max_length": p.get("MaxLength"), "nullable": p.get("Nullable")} for p in et if p.tag.split("}")[-1] == "Property"}
    return None


def read_surface(ctx: Ctx) -> None:
    """Goal_<plan>, User, the manager chain up and down, teamMembersSize, and $metadata names, types and MaxLength."""
    cfg, sf, ev = ctx.cfg, ctx.sf, ctx.ev
    plan, user = cfg.plans[0], cfg.user_id

    # Goal_<plan>: the names the service returns, vs the API guide's
    g = sf.request("GET", f"/odata/v2/Goal_{plan}", params={"$format": "json", "$filter": _user_filter(user), "$top": "1"}, note="one goal, no $select: its property names")
    goal_shape: dict[str, str] = {}
    rows = _rows(g) if g.is_success else None
    if rows:
        goal_shape = _shape(rows[0])
        ctx.add("Goal_<plan> read", OK, f"{len(goal_shape)} properties on a goal")
    else:
        ctx.add("Goal_<plan> read", WARN if g.is_success else FAIL, "the test user has no goal in this plan, so no shape from data (use $metadata below)" if g.is_success else "refused: " + sf_error(g))
    ev.findings["Goal_<plan> properties returned (name: JSON type)"] = goal_shape

    # User and teamMembersSize and the chain up and down
    u = sf.request("GET", f"/odata/v2/User({odata.quote(user)})", params={"$format": "json", "$select": USER_SELECT}, note="the test user, the API guide's fields")
    ent = _entity(u) if u.is_success else None
    user_shape = _shape(ent) if ent else {}
    ctx.add("User read", OK if ent else FAIL, f"{len(user_shape)} properties" if ent else "refused: " + sf_error(u))
    ev.findings["User properties returned for the guide's $select (name: JSON type)"] = user_shape

    t = sf.request("GET", f"/odata/v2/User({odata.quote(user)})", params={"$format": "json", "$select": "userId,teamMembersSize"}, note="teamMembersSize")
    tent = _entity(t) if t.is_success else None
    tms = tent.get("teamMembersSize") if tent else None
    tms_state = "absent" if tent is not None and "teamMembersSize" not in tent else "refused" if tent is None else ("empty" if tms in (None, "") else "present")

    down = sf.request("GET", "/odata/v2/User", params={"$format": "json", "$filter": f"manager/userId eq {odata.quote(user)}", "$select": "userId"}, note="downward: direct reports")
    drows = _rows(down) if down.is_success else None
    ctx.add("downward (direct reports)", OK if drows is not None else FAIL, f"{len(drows)} direct report(s) via $filter=manager/userId eq" if drows is not None else "refused: " + sf_error(down))
    agrees = isinstance(tms, int) and not isinstance(tms, bool) and drows is not None and tms == len(drows)
    ctx.add("teamMembersSize", OK if tms_state == "present" and agrees else WARN, f"{tms_state}" + (f", {_jtype(tms)}" if tms_state == "present" else "") + (", equals the direct-report count" if agrees else (", does NOT equal the direct-report count" if tms_state == "present" and drows is not None else "")) + f" (HTTP {t.status_code})")
    ev.findings["teamMembersSize"] = {"state": tms_state, "type": _jtype(tms) if tms_state == "present" else None, "equals_direct_report_count": agrees, "http_status": t.status_code}

    depth = 3
    up = sf.request("GET", f"/odata/v2/User({odata.quote(user)})", params={"$format": "json", "$select": chain_select(depth), "$expand": "/".join(["manager"] * depth)}, note=f"upward: $expand=manager x{depth}")
    uent = _entity(up) if up.is_success else None
    chain = []
    node = uent.get("manager") if uent else None
    while isinstance(node, dict) and "userId" in node:
        chain.append(ev.hid(node["userId"]))
        node = node.get("manager")
    ctx.add("upward (manager chain)", OK if uent is not None else FAIL, f"{len(chain)} manager(s) up (asked for {depth})" if uent is not None else "refused: " + sf_error(up))
    ev.findings["Reporting chain (counts and hashed ids)"] = {"managers_up": chain, "direct_reports": [ev.hid(x.get("userId")) for x in (drows or [])]}

    # $metadata: names, types, MaxLength
    mr, root = _metadata(sf)
    if root is None:
        ctx.add("$metadata", FAIL if not mr.is_success else WARN, "refused: " + sf_error(mr) if not mr.is_success else "the $metadata document couldn't be read (too big or not XML)")
        return
    goal_props = _entity_props(root, f"Goal_{plan}")
    user_props = _entity_props(root, "User")
    ctx.add("$metadata", OK if goal_props else WARN, f"Goal_{plan}: {len(goal_props) if goal_props else 'not found'} properties; User: {len(user_props) if user_props else 'not found'}")
    ev.findings[f"$metadata: Goal_{plan} properties (name, type, MaxLength)"] = [{"name": k, **v} for k, v in (goal_props or {}).items()]
    ev.findings["$metadata: User properties (name, type, MaxLength)"] = [{"name": k, **v} for k, v in (user_props or {}).items()]

    # the comparison report: observed vs API guide vs LLD-05
    names = set(goal_props or {}) | set(goal_shape)
    ev.findings["Goal names: observed vs API guide"] = {
        "in_guide_and_observed": sorted(set(GUIDE_GOAL) & names),
        "in_guide_NOT_observed": sorted(set(GUIDE_GOAL) - names),
        "observed_not_in_guide_count": len(names - set(GUIDE_GOAL)),
    }
    unames = set(user_props or {}) | set(user_shape)
    ev.findings["User names: observed vs API guide"] = {"in_guide_and_observed": sorted(set(GUIDE_USER) & unames), "in_guide_NOT_observed": sorted(set(GUIDE_USER) - unames)}
    table = []
    for lld, expect, prop in (("goal_description", LLD05_DESCRIPTION, cfg.fields.goal_description), ("measure_of_success", LLD05_MEASURE, cfg.fields.measure_of_success)):
        observed = (goal_props or {}).get(prop, {}).get("max_length")
        lld_name_exists = lld in (goal_props or {})
        table.append(
            {
                "LLD-05 field": lld,
                "LLD-05 expects (characters)": expect,
                "property used here (API guide name)": prop,
                "property exists": prop in (goal_props or {}),
                "observed MaxLength": observed,
                "LLD-05's own name exists as a property": lld_name_exists,
                "matches LLD-05": (observed is not None and observed.isdigit() and int(observed) == expect),
            }
        )
    ev.findings["LLD-05 lengths vs the service"] = table
    bad = [t for t in table if not t["matches LLD-05"]]
    ctx.add("LLD-05 lengths", WARN if bad else OK, "; ".join(f"{t['LLD-05 field']}: expects {t['LLD-05 expects (characters)']}, MaxLength {t['observed MaxLength']}" for t in table) + (" (divergence: file it)" if bad else ""))
    missing = sorted(set(GUIDE_GOAL) - names)
    ctx.add("names vs API guide", WARN if missing else OK, f"guide fields not observed on Goal_{plan}: {', '.join(missing)}" if missing else "every guide field was observed")


# =====================================================================================================
# sensitive (A-06)
# =====================================================================================================

_UNKNOWN_PROPERTY = re.compile(r"(?i)\b(unknown|not found|could not find|cannot find|invalid|does not exist|doesn't exist|not exist|undefined|not a valid)\b")


def _names_unknown_property(r: httpx.Response, field: str) -> bool:
    """True only if this 400's SuccessFactors error says a PROPERTY is unknown AND names `field`. The message is read
    here and never recorded. TODO(first real run): confirm the real error code and text for an unknown $select property
    (we match on wording, not on a code we haven't seen), then pin it to the code."""
    try:
        err = r.json()["error"]
        msg = err["message"]["value"] if isinstance(err.get("message"), dict) else str(err.get("message") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(field)}(?![A-Za-z0-9_])", msg)) and bool(_UNKNOWN_PROPERTY.search(msg)) and bool(re.search(r"(?i)propert|field|attribute", msg))


def classify(r: httpx.Response, field: str, *, entity_known: bool | None = None, field_in_metadata: bool | None = None) -> str:
    """present | absent | empty | 403 | 404 | query-error | other:<status>. Never the value.

    A 400 is NOT "absent" by itself: a typo'd entity path, a bad $filter or a malformed key also answer 400, and then the
    probe never asked the question. So a 400 is `absent` only if its error says the probed PROPERTY is unknown and names
    `field` (and $metadata, when we have it, doesn't list the field). If $metadata lists the field, the 400 is a
    `query-error`. Any other 400 is `other:400`. `entity_known`/`field_in_metadata` come from $metadata (None: not available)."""
    if r.status_code == 404 and entity_known is False:
        return "other:404"  # a typo'd entity path also answers 404: not an answer about the entity
    if r.status_code in (403, 404):
        return str(r.status_code)
    if r.status_code == 400:
        if field_in_metadata:
            return "query-error"  # the field exists, so our query was wrong
        if entity_known is False:
            return "other:400"  # the entity isn't in $metadata: a typo'd path, not an answer about the field
        return "absent" if _names_unknown_property(r, field) else "other:400"
    if not r.is_success:
        return f"other:{r.status_code}"
    try:
        d = r.json().get("d")
    except (ValueError, AttributeError):
        return "other:unreadable"
    rows = d.get("results") if isinstance(d, dict) and "results" in d else [d] if isinstance(d, dict) else d if isinstance(d, list) else None
    if rows is None:
        return "other:unreadable"
    rows = [x for x in rows if isinstance(x, dict)]
    if not rows:
        return "empty"
    if not any(field in x for x in rows):
        return "absent"
    return "present" if any(x.get(field) not in (None, "") for x in rows) else "empty"


def sensitive(ctx: Ctx) -> None:
    """Request each sensitive entity or field in the config and record present / absent / empty / 403 / 404 only."""
    cfg, sf, ev = ctx.cfg, ctx.sf, ctx.ev
    if not cfg.sensitive:
        ctx.add("sensitive list", FAIL, "no [[sensitive]] entries in the config: name the entities and fields to probe (compensation, past performance, race)")
        return
    table = []
    _, meta_root = _metadata(sf)  # to tell "the field doesn't exist" from "our query was wrong" (never recorded beyond names)
    if meta_root is None:
        ctx.add("$metadata", WARN, "unavailable: a 400 can't be cross-checked against the entity's properties, so it can't be called `absent` unless its error names the property")
    for item in cfg.sensitive:
        path = item.path.replace("{user_id}", odata.quote(cfg.user_id).strip("'"))
        base, _, query = path.partition("?")
        params = {**dict(parse_qsl(query)), "$select": item.field, "$format": "json"}
        try:
            r = sf.request("GET", base, params=params, note=f"sensitive: {item.label}")
        except httpx.HTTPError as e:
            table.append({"item": item.label, "entity": _entity_name(base), "field": item.field, "result": f"transport:{type(e).__name__}"})
            ctx.add(f"sensitive: {item.label}", FAIL, type(e).__name__)
            continue
        entity = _entity_name(base)
        props = _entity_props(meta_root, entity) if meta_root is not None else None
        entity_known = None if meta_root is None else props is not None
        res = classify(r, item.field, entity_known=entity_known, field_in_metadata=None if props is None else item.field in props)
        table.append({"item": item.label, "entity": entity, "field": item.field, "result": res, "http_status": r.status_code, "entity_in_metadata": entity_known})
        # Present is the finding CON23 cares about: the role CAN read it. Only the answers that really say "closed" are OK;
        # a query-error or an unexplained 400 means the question was never asked, so it is never green.
        note = {"present": " (a value came back: not shown. The role can read it)", "query-error": " (HTTP 400 although $metadata lists the field: our query is wrong. Fix the path or filter and re-run)", "other:400": " (HTTP 400 that doesn't say the property is unknown: a typo'd entity or a bad filter? The probe didn't answer the question)", "other:404": " (HTTP 404 and the entity isn't in $metadata: a typo'd path? The probe didn't answer the question)"}.get(res, "")
        ctx.add(f"sensitive: {item.label}", FAIL if res == "present" else WARN if res.startswith("other") or res == "query-error" else OK, f"{item.field}: {res}{note}")
    ev.findings["Sensitive fields: what the named test user's role gets back (never values)"] = table
    ev.findings["Reading the result"] = {"present": "a value came back (CON23 breach for this role)", "empty": "readable but blank for this person", "absent": "no such property (a 400 naming it, or not returned)", "403": "refused", "404": "no such entity", "query-error": "HTTP 400 though $metadata lists the field: the query was wrong, no answer", "other:400": "a 400 that doesn't name an unknown property: no answer"}


def _entity_name(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1].split("(")[0]


# =====================================================================================================
# write-path (A-05)
# =====================================================================================================

def synthetic(prefix: str, length: int, filler: str) -> str:
    """Exactly `length` characters: the run-marker prefix, then filler."""
    body = (filler * (length // len(filler) + 2))[: length - len(prefix)]
    return (prefix + body)[:length]


def utf8_len(s: str) -> int:
    return len(s.encode("utf-8"))


def first_diff(a: str, b: str) -> int | None:
    ab, bb = a.encode(), b.encode()
    for i, (x, y) in enumerate(zip(ab, bb)):
        if x != y:
            return i
    return None if len(ab) == len(bb) else min(len(ab), len(bb))


@dataclass(frozen=True)
class Op:
    kind: str  # CREATE | CHANGE | DELETE
    what: str


def plan_operations(cfg: PocConfig, marker: str, extended: bool) -> list[Op]:
    """Exactly what write-path would create, change and delete. `--dry-run` prints this and calls nothing."""
    where = f"Goal_{cfg.test_goal_plan_id} for the test user only, tagged [sf:poc {marker}]"
    ops = [
        Op("CREATE", f"goal A: {LLD05_DESCRIPTION}-char ASCII description + {LLD05_MEASURE}-char ASCII measure, in {where}"),
        Op("CREATE", f"goal B: {LLD05_DESCRIPTION}-char accented description + {LLD05_MEASURE}-char accented measure (more than {LLD05_DESCRIPTION} bytes), in {where}"),
        Op("CREATE", f"goal C (expected to be REFUSED): an invalid state value, in {where}"),
        Op("CREATE", f"goal D (expected to be refused or truncated): a description of {LLD05_DESCRIPTION * 10} characters, in {where}"),
    ]
    if extended:
        ops += [
            Op("CHANGE", "MERGE goal A's measure (the goal this run created)"),
            Op("CHANGE", "UPSERT goal A's measure (only the goal this run created)"),
            Op("CHANGE", "$batch: one read-only GET of goal A (no write in the batch)"),
        ]
    ops += [Op("DELETE", "every goal this run created (A, B, and C/D if they were created), then a final check that no goal tagged with the marker is left")]
    return ops


def _goal_body(cfg: PocConfig, desc: str, measure: str, state: str | None = None) -> dict:
    today = date.today()
    return {
        "userId": cfg.user_id,
        "type": "user",
        cfg.fields.goal_description: desc,
        cfg.fields.measure_of_success: measure,
        "start": odata.to_odata_date(today),
        "due": odata.to_odata_date(today + timedelta(days=60)),
        "state": state or cfg.test_goal_state,
    }


class WritePath:
    def __init__(self, ctx: Ctx, marker: str) -> None:
        self.ctx, self.marker = ctx, marker
        self.plan = ctx.cfg.test_goal_plan_id
        self.created: dict[int, str] = {}  # goal id -> label: the ONLY goals this run may change or delete

    # -- guarded primitives: every write goes through here ----------------------------------------

    def _post_goal(self, body: dict, note: str) -> httpx.Response:
        assert body["userId"] == self.ctx.cfg.user_id  # only the named test user's own goals
        return self.ctx.sf.request("POST", f"/odata/v2/Goal_{self.plan}", params={"$format": "json"}, json=body, note=note)  # an Insert: never retried

    def _ours(self, goal_id: int) -> int:
        if goal_id not in self.created:
            raise AssertionError("refusing to touch a goal this run did not create")
        return goal_id

    def _ref(self, goal_id: int) -> str:
        return f"/odata/v2/Goal_{self.plan}({self._ours(goal_id)}L)"

    def _created_id(self, r: httpx.Response, desc: str) -> int | None:
        from .run import _created_id as find  # the same lookup the `check` command uses

        return find(self.ctx.sf, self.plan, r, desc)

    def _read_back(self, goal_id: int) -> dict | None:
        cfg = self.ctx.cfg
        r = self.ctx.sf.request("GET", self._ref(goal_id), params={"$format": "json", "$select": f"id,userId,modifier,{cfg.fields.goal_description},{cfg.fields.measure_of_success}"}, note="read back the goal this run created")
        return _entity(r) if r.is_success else None

    # -- the operations -----------------------------------------------------------------------------

    def insert(self, label: str, desc: str, measure: str, *, expect: str) -> tuple[int | None, httpx.Response]:
        ctx, cfg = self.ctx, self.ctx.cfg
        r = self._post_goal(_goal_body(cfg, desc, measure), label)
        gid = self._created_id(r, desc) if r.is_success else None
        if gid is not None:
            self.created[gid] = label
        return gid, r

    def roundtrip(self, label: str, desc: str, measure: str, *, accented: bool) -> dict:
        ctx, cfg = self.ctx, self.ctx.cfg
        gid, r = self.insert(label, desc, measure, expect="created")
        out: dict = {"label": label, "http_status": r.status_code, "sent": {"description_chars": len(desc), "description_bytes": utf8_len(desc), "measure_chars": len(measure), "measure_bytes": utf8_len(measure)}}
        if not r.is_success:
            out["result"] = "refused: " + sf_error(r)
            ctx.add(f"insert {label}", WARN, out["result"] + (" (a validation refusal at the limit: the limit may count bytes, see the report)" if accented else " (refused AT the documented limit)"))
            return out
        if gid is None:
            out["result"] = "created, but its id couldn't be found"
            ctx.add(f"insert {label}", FAIL, "created but the id couldn't be found: look for the marker and delete it")
            return out
        got = self._read_back(gid)
        if got is None:
            out["result"] = "created, read back failed"
            ctx.add(f"insert {label}", FAIL, f"created goal {gid} but couldn't read it back")
            return out
        gd, gm = str(got.get(cfg.fields.goal_description) or ""), str(got.get(cfg.fields.measure_of_success) or "")
        same_d, same_m = gd.encode() == desc.encode(), gm.encode() == measure.encode()
        out.update(
            {
                "goal_id": gid,
                "modifier": got.get("modifier"),
                "returned": {"description_chars": len(gd), "description_bytes": utf8_len(gd), "measure_chars": len(gm), "measure_bytes": utf8_len(gm)},
                "description_byte_for_byte": same_d,
                "measure_byte_for_byte": same_m,
                "description_first_difference_at_byte": None if same_d else first_diff(desc, gd),
                "measure_first_difference_at_byte": None if same_m else first_diff(measure, gm),
            }
        )
        # This run created the goal: its values may be kept. The two long texts as length + hash, the rest as they are.
        ctx.ev.created.append({"label": label, "plan": self.plan, "goal_id": gid, "userId": got.get("userId"), "modifier": got.get("modifier"), "description_sha256": hashlib.sha256(desc.encode()).hexdigest()[:16], "measure_sha256": hashlib.sha256(measure.encode()).hexdigest()[:16]})
        if same_d and same_m:
            ctx.add(f"insert {label}", OK, f"goal {gid}: description {len(desc)} chars/{utf8_len(desc)} bytes and measure {len(measure)} chars/{utf8_len(measure)} bytes came back byte for byte")
            out["result"] = "identical"
        else:
            out["result"] = "TRUNCATED or altered (SAP KBA 3785922)"
            ctx.add(f"insert {label}", WARN, f"FINDING: goal {gid} came back different: description {len(gd)} chars/{utf8_len(gd)} bytes (sent {len(desc)}/{utf8_len(desc)}), measure {len(gm)}/{utf8_len(gm)} (sent {len(measure)}/{utf8_len(measure)}). Silent truncation: KBA 3785922")
        return out

    def unit_verdict(self, ascii_res: dict, accent_res: dict) -> str:
        """Does the limit count characters or bytes? From the accented goal's fate, with the ASCII goal as the control."""
        if ascii_res.get("result") != "identical":
            return "undetermined: the ASCII control goal didn't round-trip, so the accented result can't be read"
        sent = accent_res["sent"]
        if accent_res.get("result") == "identical":
            return f"characters (the accented text, {sent['description_chars']} chars / {sent['description_bytes']} bytes, round-tripped whole: a {LLD05_DESCRIPTION}-byte limit would have cut it)"
        if str(accent_res.get("result", "")).startswith("refused"):
            return f"bytes (the accented text, {sent['description_chars']} chars but {sent['description_bytes']} bytes, was refused while {LLD05_DESCRIPTION} ASCII chars were accepted)"
        ret = accent_res.get("returned", {})
        if ret and ret["description_bytes"] <= LLD05_DESCRIPTION < sent["description_bytes"]:
            return f"bytes (silently cut to {ret['description_bytes']} bytes / {ret['description_chars']} chars: KBA 3785922)"
        return "undetermined (truncated, but not at a byte boundary we can explain)"

    def validation_failures(self) -> list[dict]:
        ctx, cfg = self.ctx, self.ctx.cfg
        out = []
        # a bad enum
        gid, r = self._post_goal_tracked("bad state", _goal_body(cfg, synthetic(f"[sf:poc {self.marker}] ", 60, FILLER_ASCII), "validation probe", state="NOT_A_STATE"))
        if not r.is_success:
            out.append({"probe": "invalid state value", "http_status": r.status_code, "result": "refused: " + sf_error(r)})
            ctx.add("validation failure (bad state)", OK, f"refused as intended: {sf_error(r)}")
        else:
            out.append({"probe": "invalid state value", "http_status": r.status_code, "result": "ACCEPTED", "goal_id": gid})
            ctx.add("validation failure (bad state)", WARN, f"FINDING: an invalid state was ACCEPTED (goal {gid}); it will be deleted")
        # an over-length description
        big = synthetic(f"[sf:poc {self.marker}] ", LLD05_DESCRIPTION * 10, FILLER_ASCII)
        gid, r = self._post_goal_tracked("over-length description", _goal_body(cfg, big, "validation probe"))
        if not r.is_success:
            out.append({"probe": f"description of {len(big)} chars", "http_status": r.status_code, "result": "refused: " + sf_error(r)})
            ctx.add("validation failure (over-length)", OK, f"refused as intended: {sf_error(r)}")
        else:
            got = self._read_back(gid) if gid is not None else None
            kept = len(str((got or {}).get(cfg.fields.goal_description) or ""))
            out.append({"probe": f"description of {len(big)} chars", "http_status": r.status_code, "result": f"ACCEPTED, {kept} chars kept", "goal_id": gid})
            ctx.add("validation failure (over-length)", WARN, f"FINDING: {len(big)} chars were ACCEPTED and {kept} kept (silent truncation, not a validation error)")
        return out

    def _post_goal_tracked(self, label: str, body: dict) -> tuple[int | None, httpx.Response]:
        r = self._post_goal(body, label)
        gid = None
        if r.is_success:
            gid = self._created_id(r, body[self.ctx.cfg.fields.goal_description])
            if gid is not None:
                self.created[gid] = label
        return gid, r

    def extended(self, gid: int) -> list[dict]:
        ctx, cfg = self.ctx, self.ctx.cfg
        out: list[dict] = []
        new = synthetic(f"[sf:poc {self.marker}] merged ", 120, FILLER_ASCII)
        # MERGE (TODO(first real run): confirm the verb; SuccessFactors takes X-HTTP-Method: MERGE on a POST, or a MERGE request)
        r = ctx.sf.request("POST", self._ref(gid), headers={"X-HTTP-Method": "MERGE"}, json={cfg.fields.measure_of_success: new}, note="MERGE goal A (created by this run)")
        got = self._read_back(gid) if r.is_success else None
        ok = bool(got) and str(got.get(cfg.fields.measure_of_success)) == new
        out.append({"op": "MERGE", "http_status": r.status_code, "applied": ok})
        ctx.add("MERGE", OK if ok else WARN, "applied and read back" if ok else f"not applied: {sf_error(r)}")
        # UPSERT, only against the goal this run created (self._ours enforces it)
        new2 = synthetic(f"[sf:poc {self.marker}] upserted ", 120, FILLER_ASCII)
        body = {"__metadata": {"uri": f"Goal_{self.plan}({self._ours(gid)}L)", "type": f"SFOData.Goal_{self.plan}"}, cfg.fields.measure_of_success: new2}
        r = ctx.sf.request("POST", "/odata/v2/upsert", params={"$format": "json"}, json=body, note="UPSERT goal A (created by this run)")
        shape = None
        try:
            d = r.json().get("d")
            first = d[0] if isinstance(d, list) and d else d
            shape = {k: _jtype(v) for k, v in first.items()} if isinstance(first, dict) else None
            status_field = first.get("status") if isinstance(first, dict) else None
        except (ValueError, AttributeError):
            status_field = None
        got = self._read_back(gid) if r.is_success else None
        ok = bool(got) and str(got.get(cfg.fields.measure_of_success)) == new2
        out.append({"op": "UPSERT", "http_status": r.status_code, "per_record_status": status_field, "reply_shape": shape, "applied": ok})
        ctx.add("UPSERT", OK if ok else WARN, (f"applied and read back; per-record status {status_field!r} (HTTP {r.status_code})" if ok else f"not applied: {sf_error(r)}") + " (upsert can hide a failure behind HTTP 200: the read-back is the proof)")
        # $batch: one read-only GET
        boundary = "batch_" + secrets.token_hex(6)
        part = f"--{boundary}\r\nContent-Type: application/http\r\nContent-Transfer-Encoding: binary\r\n\r\nGET Goal_{self.plan}({gid}L)?$format=json&$select=id HTTP/1.1\r\nAccept: application/json\r\n\r\n\r\n--{boundary}--\r\n"
        r = ctx.sf.request("POST", "/odata/v2/$batch", content=part.encode(), headers={"Content-Type": f"multipart/mixed; boundary={boundary}", "Accept": "multipart/mixed"}, note="$batch probe: one read-only GET")
        ctype = r.headers.get("content-type", "")
        parts_ok = len(re.findall(rb"HTTP/1\.1 200", r.content))
        out.append({"op": "$batch (read-only)", "http_status": r.status_code, "response_content_type": ctype.split(";")[0], "parts_answered_200": parts_ok})
        ctx.add("$batch probe", OK if r.is_success and parts_ok else WARN, f"HTTP {r.status_code}, {ctype.split(';')[0] or 'no content-type'}, {parts_ok} part(s) answered 200 (writes inside a batch were not tried)")
        return out

    # -- cleanup, asserted ----------------------------------------------------------------------------

    def cleanup(self) -> list[int]:
        """Deletes every goal this run created, then checks none tagged with the marker is left. Returns what is left."""
        ctx, cfg = self.ctx, self.ctx.cfg
        for gid in list(self.created):
            try:
                d = ctx.sf.request("DELETE", self._ref(gid), note="cleanup: delete a goal this run created")
                if d.is_success:
                    del self.created[gid]
            except httpx.HTTPError:
                pass
        left = self._leftovers()
        if left:  # one more attempt at what the check found (goals made by a call whose reply we lost)
            for gid in left:
                try:
                    ctx.sf.request("DELETE", f"/odata/v2/Goal_{self.plan}({gid}L)", note="cleanup: second attempt, found by marker")
                except httpx.HTTPError:
                    pass
            left = self._leftovers()
        return left

    MAX_PAGES = 200

    def _leftovers(self) -> list[int]:
        """Goal ids of the test user's goals still tagged with the run marker, found by PAGING through all of the user's
        goals in the plan (server-driven paging: follow `__next` exactly as given). A check that read only page one could
        call a leftover on page two "clean". Couldn't read everything: [-1], which is never clean.

        TODO(first real run): confirm the paging works as assumed (a `__next` on Goal_<plan>). A server-side filter on the
        marker (`substringof('[sf:poc <marker>]', name)`) would need one page only; it isn't used because it isn't known
        to be supported on this property, and the paging check works whatever the filter support."""
        cfg, sf = self.ctx.cfg, self.ctx.sf
        desc = cfg.fields.goal_description
        tag = f"[sf:poc {self.marker}]"
        found: list[int] = []
        try:
            r = sf.request("GET", f"/odata/v2/Goal_{self.plan}", params={"$format": "json", "$filter": _user_filter(cfg.user_id), "$select": f"id,{desc}"}, note="cleanup check: any goal still tagged with the marker? (page 1)")
            for page in range(1, self.MAX_PAGES + 1):
                rows = _rows(r) if r.is_success else None
                if rows is None:
                    return sorted(self.created) or [-1]
                found += [int(x["id"]) for x in rows if tag in str(x.get(desc) or "") and str(x.get("id", "")).isdigit()]
                try:
                    nxt = odata.next_link(r.json())
                except (ValueError, AttributeError):
                    nxt = None
                if not nxt:
                    return sorted(found)
                r = sf.follow(nxt, note=f"cleanup check: page {page + 1}")
        except (httpx.HTTPError, ValueError):
            return sorted(self.created) or [-1]
        return sorted(self.created) or [-1]  # more pages than we are willing to read: not proven clean


def write_path(ctx: Ctx, marker: str, *, extended: bool) -> None:
    """A-05: insert, read back, exact-length round trips, a validation failure, (--extended) merge, upsert and $batch. Always cleans up."""
    wp = WritePath(ctx, marker)
    prefix = f"[sf:poc {marker}] "
    findings: dict = {"run marker": marker}
    try:
        ascii_res = wp.roundtrip("A: ASCII at the limit", synthetic(prefix + "ASCII ", LLD05_DESCRIPTION, FILLER_ASCII), synthetic(prefix + "ASCII ", LLD05_MEASURE, FILLER_ASCII), accented=False)
        accent_res = wp.roundtrip("B: accented at the limit", synthetic(prefix + "accented ", LLD05_DESCRIPTION, FILLER_ACCENTED), synthetic(prefix + "accented ", LLD05_MEASURE, FILLER_ACCENTED), accented=True)
        findings["Exact-length round trips (KBA 3785922)"] = [ascii_res, accent_res]
        verdict = wp.unit_verdict(ascii_res, accent_res)
        findings["Does the limit count characters or bytes?"] = verdict
        ctx.add("limit unit", OK if not verdict.startswith("undetermined") else WARN, verdict)
        findings["Validation failures (never an auth failure)"] = wp.validation_failures()
        if extended:
            gid = ascii_res.get("goal_id")
            if gid is None:
                ctx.add("--extended", SKIPPED, "goal A wasn't created, so there is nothing of this run's to merge or upsert")
            else:
                findings["Extended: Merge, Upsert, $batch"] = wp.extended(int(gid))
    finally:
        # Asserted even when a step above raised: delete, then check nothing tagged with the marker is left.
        left = wp.cleanup()
        findings["Cleanup"] = {"goals_left_behind": left}
        ctx.ev.findings.update(findings)
        if left:
            ctx.add("cleanup", FAIL, f"LEFT BEHIND in plan {wp.plan}: goal id(s) {', '.join(map(str, left)) if left != [-1] else '(could not check)'} tagged [sf:poc {marker}]. Delete by hand")
        else:
            ctx.add("cleanup", OK, f"every goal this run created is deleted; no goal tagged [sf:poc {marker}] is left")
