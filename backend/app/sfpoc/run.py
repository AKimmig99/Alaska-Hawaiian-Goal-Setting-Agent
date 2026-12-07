"""The `check` command: the original proof, for either flow. One result per step. Outcomes only: no token,
assertion, key or goal text is ever returned or printed, except the test goal's own marker."""

from __future__ import annotations

import re
import secrets
import time
from collections.abc import Callable
from datetime import date, timedelta

import httpx

from ..connectors.errors import ConnectorError, Unavailable
from ..connectors.successfactors import odata
from ..connectors.successfactors.ias_exchange import exchange
from ..connectors.successfactors.signing import SigningKey
from . import login
from .auth import acquire
from .common import FAIL, OK, SKIPPED, WARN, Step, failed as _failed, sf_error as _sf_error
from .config import PocConfig
from .evidence import Evidence
from .sfhttp import SfOData

TEST_GOAL_PREFIX = "[sf:poc test goal"
_ID_IN_URI = re.compile(r"\((\d+)L\)")

__all__ = ["FAIL", "OK", "SKIPPED", "WARN", "SfOData", "Step", "run"]


def run(
    cfg: PocConfig,
    *,
    ias_http: httpx.Client | None = None,
    sf_http: httpx.Client,
    user_token_file: str | None = None,
    no_write: bool = False,
    expect_refused: bool = False,
    open_browser: login.OpenBrowser | None = None,
    emit: Callable[[Step], None] = lambda s: None,
    announce: Callable[[str], None] = print,
    now: Callable[[], float] = time.time,
    evidence: Evidence | None = None,
    signing_key: SigningKey | None = None,
    assertion_token: str = "id",
) -> list[Step]:
    steps: list[Step] = []

    def add(name: str, status: str, detail: str) -> Step:
        s = Step(name, status, detail)
        steps.append(s)
        emit(s)
        if evidence is not None:
            evidence.step(name, status, detail)
        return s

    access = acquire(cfg, ias_http=ias_http, sf_http=sf_http, add=add, evidence=evidence, user_token_file=user_token_file, open_browser=open_browser, announce=announce, now=now, signing_key=signing_key, assertion_token=assertion_token)
    if access is None:
        return steps
    sf = access.sf
    plan = cfg.test_goal_plan_id

    # 3. read the person's goals
    try:
        r = sf.request("GET", f"/odata/v2/Goal_{plan}", params={"$format": "json", "$filter": f"userId eq {odata.quote(cfg.user_id)}", "$select": "id,userId"})
    except httpx.HTTPError as e:
        add("read own goals", FAIL, type(e).__name__)
        return steps
    if r.is_success:
        add("read own goals", OK, f"{len(odata.results(r.json()))} goal(s) in plan {plan}")
    else:
        add("read own goals", FAIL, "refused: " + _sf_error(r))

    # 4. write, read back who is recorded, delete
    if no_write:
        add("create test goal", SKIPPED, "--no-write")
        add("recorded modifier", SKIPPED, "--no-write")
        add("delete test goal", SKIPPED, "--no-write")
    else:
        _write_cycle(sf, cfg, add)

    # 5. a field this role shouldn't see
    _probe(sf, cfg, add)

    # 6. a user outside the pilot group is refused (separate from the field probe)
    if expect_refused and access.ias is None:
        add("non-pilot refused", SKIPPED, "--expect-refused applies to the ias flow (IAS refuses the exchange); saml-keyvault has no per-user refusal here")
    elif expect_refused:
        ias, sign_in, ias_http = access.ias, access.sign_in, access.ias_http
        try:
            other_token = sign_in()  # the same kind of token as the first sign-in's
        except (ConnectorError, OSError) as e:
            add("non-pilot refused", FAIL, "couldn't sign in the non-pilot user: " + _failed(e))
            return steps
        try:
            exchange(ias_http, ias, other_token, now=now)
        except Unavailable as e:
            add("non-pilot refused", WARN, "IAS unavailable, so no verdict: " + _failed(e))
        except ConnectorError as e:
            add("non-pilot refused", OK, f"refused as intended: OAuth error {e.code!r} (HTTP {e.http_status}). Match on this code")
        else:
            add("non-pilot refused", FAIL, "IAS ISSUED a token to a user who should be outside the pilot group: the app isn't restricted to it")
    return steps


def _write_cycle(sf: SfOData, cfg: PocConfig, add: Callable[[str, str, str], Step]) -> None:
    plan, marker = cfg.test_goal_plan_id, secrets.token_hex(4)
    name = f"{TEST_GOAL_PREFIX} {marker}] safe to delete"
    today = date.today()
    body = {
        "userId": cfg.user_id,
        "type": "user",
        "name": name,
        "metric": "sf:poc test goal",
        "start": odata.to_odata_date(today),
        "due": odata.to_odata_date(today + timedelta(days=60)),
        "state": cfg.test_goal_state,
    }
    try:
        r = sf.request("POST", f"/odata/v2/Goal_{plan}", params={"$format": "json"}, json=body)  # an Insert, never retried
    except httpx.HTTPError as e:
        add("create test goal", FAIL, type(e).__name__)
        return
    if not r.is_success:
        add("create test goal", FAIL, "refused: " + _sf_error(r))
        return
    goal_id = _created_id(sf, plan, r, name)
    if goal_id is None:
        add("create test goal", FAIL, f"the goal was probably created but its id couldn't be found: look for '{TEST_GOAL_PREFIX} {marker}]' in plan {plan} and delete it")
        return
    add("create test goal", OK, f"created goal {goal_id} in plan {plan}, marker {marker}")

    ref = f"/odata/v2/Goal_{plan}({goal_id}L)"
    try:
        g = sf.request("GET", ref, params={"$format": "json", "$select": "id,userId,modifier,lastModified"})
        if g.is_success:
            e = odata.entity(g.json())
            modifier = e.get("modifier")
            same = "the signed-in user" if modifier == cfg.user_id else "NOT the signed-in user"
            add("recorded modifier", OK if modifier == cfg.user_id else WARN, f"modifier = {modifier!r}: {same}; lastModified {'present' if e.get('lastModified') else 'absent'}")
        else:
            add("recorded modifier", FAIL, "refused: " + _sf_error(g))
    except (httpx.HTTPError, ValueError) as e:
        add("recorded modifier", FAIL, type(e).__name__)

    try:
        d = sf.request("DELETE", ref)
        gone = sf.request("GET", ref, params={"$format": "json", "$select": "id"}) if d.is_success else None
        if d.is_success and gone is not None and gone.status_code == 404:
            add("delete test goal", OK, f"goal {goal_id} deleted and no longer readable")
        elif d.is_success:
            add("delete test goal", WARN, f"delete answered {d.status_code} but goal {goal_id} is still readable (HTTP {gone.status_code if gone is not None else '?'})")
        else:
            add("delete test goal", FAIL, f"LEFT BEHIND: goal {goal_id} in plan {plan} (marker {marker}); delete it by hand. " + _sf_error(d))
    except httpx.HTTPError as e:
        add("delete test goal", FAIL, f"LEFT BEHIND: goal {goal_id} in plan {plan} (marker {marker}); delete it by hand. {type(e).__name__}")


def _created_id(sf: SfOData, plan: int, r: httpx.Response, name: str) -> int | None:
    """The new goal's id from the Insert reply, else from a lookup by its marker name."""
    try:
        d = r.json().get("d")
        if isinstance(d, dict):
            if str(d.get("id", "")).isdigit():
                return int(d["id"])
            m = _ID_IN_URI.search(str((d.get("__metadata") or {}).get("uri", "")))
            if m:
                return int(m.group(1))
    except (ValueError, AttributeError):
        pass
    try:
        look = sf.request("GET", f"/odata/v2/Goal_{plan}", params={"$format": "json", "$filter": f"name eq {odata.quote(name)}", "$select": "id,name"})
        rows = odata.results(look.json()) if look.is_success else []
    except (httpx.HTTPError, ValueError):
        return None
    return int(rows[0]["id"]) if len(rows) == 1 and str(rows[0].get("id", "")).isdigit() else None


def _probe(sf: SfOData, cfg: PocConfig, add: Callable[[str, str, str], Step]) -> None:
    if cfg.probe is None:
        add("restricted field", SKIPPED, "no [probe] in the config")
        return
    path = cfg.probe.path.replace("{user_id}", odata.quote(cfg.user_id).strip("'"))
    try:
        r = sf.request("GET", path, params={"$format": "json", "$select": cfg.probe.field})
    except httpx.HTTPError as e:
        add("restricted field", FAIL, type(e).__name__)
        return
    label = f"field {cfg.probe.field!r}"
    if r.status_code == 403:
        add("restricted field", OK, f"{label}: refused (403), as intended")
    elif r.is_success:
        try:
            d = r.json().get("d")
            rows = odata.results(r.json()) if isinstance(d, dict) and "results" in d else [d]
            values = [x.get(cfg.probe.field) for x in rows if isinstance(x, dict)]
        except (ValueError, AttributeError):
            add("restricted field", WARN, f"{label}: the reply wasn't OData JSON")
            return
        if any(v not in (None, "") for v in values):
            add("restricted field", FAIL, f"{label}: a value CAME BACK (not shown). This role can read it: check the role-based permissions")
        else:
            add("restricted field", OK, f"{label}: came back empty, as intended")
    else:
        add("restricted field", WARN, f"{label}: neither empty nor 403: " + _sf_error(r))
