"""An in-process fake of the SuccessFactors OData v2 API, for mock mode and tests.

It is a small server, not canned replies: it verifies the signed SAML assertion at /oauth/token,
issues tokens, and answers the documented query subset ($filter `userId eq` / `manager/userId eq`,
$select, $expand=manager/... up to 10 levels, server paging with `__next`) over an invented dataset,
in SuccessFactors' own envelopes. Role-based visibility is emulated: a person sees their own goals
and those of people in their reporting chain below them; anything else comes back empty or 404.

Tests can inject one-shot faults (`inject`) to exercise errors, 429s and token expiry.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode

import httpx
from lxml import etree
from signxml import XMLVerifier

from .token import GRANT, SAML

DATASET_PATH = Path(__file__).with_name("fixtures") / "dataset.json"

_GOALS = re.compile(r"^/odata/v2/Goal_(\d+)$")
_GOAL = re.compile(r"^/odata/v2/Goal_(\d+)\((\d+)L\)$")
_USER = re.compile(r"^/odata/v2/User\('([^']+)'\)$")
_EQ = re.compile(r"^(userId|manager/userId) eq '((?:[^']|'')*)'$")


def _err(status: int, code: str, value: str, outer: str = "COE_GENERAL_BAD_REQUEST") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": outer, "message": {"lang": "en-US", "value": f"[{code}]{value}"}}})


def load_dataset(path: Path = DATASET_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class FakeSuccessFactors:
    def __init__(self, *, base_url: str, cert_pem: bytes, company_id: str, client_id: str, dataset: dict | None = None, page_size: int = 1000) -> None:
        data = dataset or load_dataset()
        self.base_url = base_url.rstrip("/")
        self.cert_pem = cert_pem
        self.company_id = company_id
        self.client_id = client_id
        self.page_size = page_size
        self.plans = list(data["GoalPlanTemplate"])
        self.goals: dict[int, list[dict]] = {int(k): list(v) for k, v in data["Goal"].items()}
        self.users: dict[str, dict] = {u["userId"]: u for u in data["User"]}
        self.tokens: dict[str, str] = {}
        self._faults: list[tuple[str, str, httpx.Response]] = []

    # -- test hooks --------------------------------------------------------------------------

    def inject(self, method: str, path_contains: str, response: httpx.Response, times: int = 1) -> None:
        for _ in range(times):
            self._faults.append((method.upper(), path_contains, response))

    def expire_tokens(self) -> None:
        self.tokens.clear()

    # -- dispatch ----------------------------------------------------------------------------

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        for i, (method, needle, response) in enumerate(self._faults):
            if method == request.method and needle in path:
                del self._faults[i]
                return response
        if request.method == "POST" and path == "/oauth/token":
            return self._token(request)
        caller = self.tokens.get(request.headers.get("Authorization", "").removeprefix("Bearer ").strip())
        if caller is None:
            return _err(401, "LGN0007", "Invalid or expired access token.", "LGN_ERROR")
        params = dict(request.url.params)
        if request.method == "GET" and path == "/odata/v2/GoalPlanTemplate":
            return self._page(path, params, [self._plan(p) for p in self.plans])
        if request.method == "GET" and path == "/odata/v2/getDefaultGoalPlanTemplateId":
            default = next((p["id"] for p in self.plans if p.get("defaultTemplate")), self.plans[-1]["id"])
            # The guide's example returns this key (p.2754); clients read the value, not the key.
            return httpx.Response(200, json={"d": {"getDefaultDevGoalPlanTemplateId": default}})
        if m := _GOALS.match(path):
            if request.method == "POST":
                return self._create(caller, int(m.group(1)), request)
            return self._goal_list(caller, int(m.group(1)), path, params)
        if request.method == "GET" and (m := _GOAL.match(path)):
            return self._goal_one(caller, int(m.group(1)), int(m.group(2)))
        if request.method == "GET" and (m := _USER.match(path)):
            return self._user_one(m.group(1).replace("''", "'"), params)
        if request.method == "GET" and path == "/odata/v2/User":
            return self._user_list(path, params)
        return _err(404, "COE0028", "Resource not found for the segment.")

    # -- auth --------------------------------------------------------------------------------

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        bad = lambda why: httpx.Response(401, json={"error": {"code": "OAUTH2_ERROR_UNABLE_TO_VERIFY_SAML_ASSERTION", "message": {"lang": "en-US", "value": why}}})  # noqa: E731
        if form.get("grant_type") != GRANT:
            return bad("unsupported grant_type")
        if form.get("company_id") != self.company_id or form.get("client_id") != self.client_id:
            return bad("unknown company or client")
        try:
            xml = base64.b64decode(form.get("assertion", ""), validate=True)
            verified = XMLVerifier().verify(xml, x509_cert=self.cert_pem).signed_xml
        except Exception:
            return bad("the assertion signature could not be verified")
        ns = {"s": SAML}
        user = verified.findtext("s:Subject/s:NameID", namespaces=ns)
        conf = verified.find("s:Subject/s:SubjectConfirmation/s:SubjectConfirmationData", ns)
        audience = verified.findtext("s:Conditions/s:AudienceRestriction/s:Audience", namespaces=ns)
        api_key = verified.findtext("s:AttributeStatement/s:Attribute[@Name='api_key']/s:AttributeValue", namespaces=ns)
        if conf is None or conf.get("Recipient") != f"{self.base_url}/oauth/token":
            return bad("Recipient does not match the token endpoint")
        not_after = datetime.fromisoformat(conf.get("NotOnOrAfter", "").replace("Z", "+00:00"))
        if not_after < datetime.now(timezone.utc):
            return bad("the assertion has expired")
        if not audience or api_key != self.client_id:
            return bad("audience or api_key missing")
        if user not in self.users:
            return bad("unknown user")
        token = f"mock-{uuid.uuid4().hex}"
        self.tokens[token] = user
        return httpx.Response(200, json={"access_token": token, "token_type": "Bearer", "expires_in": 86399})

    # -- helpers -----------------------------------------------------------------------------

    def _below(self, manager: str) -> set[str]:
        out: set[str] = set()
        queue = [manager]
        while queue:
            m = queue.pop()
            for u in self.users.values():
                if u.get("managerId") == m and u["userId"] not in out:
                    out.add(u["userId"])
                    queue.append(u["userId"])
        return out

    def _can_see(self, caller: str, target: str) -> bool:
        return caller == target or target in self._below(caller)

    def _meta(self, uri: str, typ: str) -> dict:
        return {"uri": f"{self.base_url}/odata/v2/{uri}", "type": f"SFOData.{typ}"}

    def _plan(self, p: dict) -> dict:
        return {"__metadata": self._meta(f"GoalPlanTemplate({p['id']}L)", "GoalPlanTemplate"), **{k: v for k, v in p.items()}}

    def _user(self, u: dict) -> dict:
        out = {"__metadata": self._meta(f"User('{u['userId']}')", "User")}
        out.update({k: v for k, v in u.items() if k != "managerId"})
        out["manager"] = {"__deferred": {"uri": f"{self.base_url}/odata/v2/User('{u['userId']}')/manager"}}
        return out

    @staticmethod
    def _select(item: dict, params: dict) -> dict:
        sel = params.get("$select")
        if not sel:
            return item
        keep = {s.split("/")[0] for s in sel.split(",")}
        return {k: v for k, v in item.items() if k == "__metadata" or k in keep}

    def _page(self, path: str, params: dict, items: list[dict]) -> httpx.Response:
        size = self.page_size
        if params.get("customPageSize", "").isdigit():
            size = max(1, min(int(params["customPageSize"]), 999))
        skip = int(params.get("$skiptoken", "0") or 0)
        page = [self._select(i, params) for i in items[skip : skip + size]]
        body: dict = {"results": page}
        if skip + size < len(items):
            rest = {k: v for k, v in params.items() if k != "$skiptoken"}
            body["__next"] = f"{self.base_url}{path}?{urlencode({**rest, '$skiptoken': str(skip + size)})}"
        return httpx.Response(200, json={"d": body})

    @staticmethod
    def _filter(params: dict) -> tuple[str, str] | None:
        f = params.get("$filter")
        if not f:
            return None
        m = _EQ.match(f.strip())
        if not m:
            return ("unsupported", "")
        return m.group(1), m.group(2).replace("''", "'")

    # -- goals -------------------------------------------------------------------------------

    def _goal_entity(self, plan_id: int, g: dict) -> dict:
        return {**g, "__metadata": self._meta(f"Goal_{plan_id}({g['id']}L)", f"Goal_{plan_id}")}

    def _goal_list(self, caller: str, plan_id: int, path: str, params: dict) -> httpx.Response:
        if plan_id not in self.goals:
            return _err(404, "COE0028", "Entity set not found.")
        flt = self._filter(params)
        if flt and flt[0] != "userId":
            return _err(400, "COE0018", "Unsupported filter.")
        target = flt[1] if flt else None
        items = [g for g in self.goals[plan_id] if (target is None or g["userId"] == target) and self._can_see(caller, g["userId"])]
        return self._page(path, params, [self._goal_entity(plan_id, g) for g in items])

    def _goal_one(self, caller: str, plan_id: int, goal_id: int) -> httpx.Response:
        g = next((g for g in self.goals.get(plan_id, []) if int(g["id"]) == goal_id), None)
        if g is None or not self._can_see(caller, g["userId"]):
            return _err(404, "COE0028", "Entity not found.")
        return httpx.Response(200, json={"d": self._goal_entity(plan_id, g)})

    def _create(self, caller: str, plan_id: int, request: httpx.Request) -> httpx.Response:
        if plan_id not in self.goals:
            return _err(404, "COE0028", "Entity set not found.")
        body = json.loads(request.content or b"{}")
        if body.get("userId") != caller:
            return _err(403, "COE0001", "NotAuthorized", "COE_NOT_AUTHORIZED")
        new_id = 1 + max((int(g["id"]) for gs in self.goals.values() for g in gs), default=1000)
        stamp = f"/Date({int(datetime.now(timezone.utc).timestamp() * 1000)})/"
        g = {"id": str(new_id), "userId": caller, "type": "user", "flag": 0, "name": body.get("name", ""), "metric": body.get("metric"),
             "category": body.get("category"), "start": body.get("start"), "due": body.get("due"), "state": body.get("state"),
             "stateLabel": body.get("state"), "lastModified": stamp, "modifier": caller}
        self.goals[plan_id].append(g)
        return httpx.Response(201, json={"d": self._goal_entity(plan_id, g)})

    # -- users -------------------------------------------------------------------------------

    def _user_one(self, user_id: str, params: dict) -> httpx.Response:
        u = self.users.get(user_id)
        if u is None:
            return _err(404, "COE0028", "Entity not found.")
        depth = 0
        expand = params.get("$expand", "")
        if expand:
            parts = expand.split("/")
            if any(p != "manager" for p in parts):
                return _err(400, "COE0018", "Unsupported $expand.")
            if len(parts) > 10:
                return _err(454, "COE0046", "Expand depth limit exceeded.")
            depth = len(parts)
        return httpx.Response(200, json={"d": self._expanded(u, depth, params)})

    def _expanded(self, u: dict, depth: int, params: dict) -> dict:
        out = self._select(self._user(u), params) if depth == 0 or "$select" in params else self._user(u)
        if depth:
            mgr = self.users.get(u.get("managerId") or "")
            # A nested $select ("manager/userId") applies to the expanded manager, as in OData v2.
            nested = [s[len("manager/") :] for s in params.get("$select", "").split(",") if s.startswith("manager/")]
            out["manager"] = self._expanded(mgr, depth - 1, {"$select": ",".join(nested)} if nested else {}) if mgr else None
            if out["manager"] is None:
                del out["manager"]
        return out

    def _user_list(self, path: str, params: dict) -> httpx.Response:
        flt = self._filter(params)
        if not flt or flt[0] != "manager/userId":
            return _err(400, "COE0018", "Unsupported filter.")
        items = [self._user(u) for u in self.users.values() if u.get("managerId") == flt[1]]
        return self._page(path, params, items)
