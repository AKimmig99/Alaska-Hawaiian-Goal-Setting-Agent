"""The SuccessFactors OData v2 client, for goals and the reporting chain. Mock and live run this.

It acts as one person: the token provider it's built with mints that person's token, and the
client has no other way to get one (CON18). Rules from the 2H 2026 guide:
- Retry only 5xx other than 500; never retry 400/401/404 or an Insert (p.268-269). In the web path
  the backoff is short and bounded (the guide's 1-5 minutes suits batch jobs, not a page load).
- 429 honours Retry-After up to a small cap; past it, the caller shows "unavailable".
- Any 401 (LGN0006/LGN0007 expired or invalid, LGN0022 and the rest): drop the cached token, mint
  a new one once, then fail.
- Follow `__next` only on the API server's own origin; anything else is refused.
- /odata/v2/Goal has a 50/min budget shared across the whole tenant (p.45); a local guard below
  it raises before the vendor would. Given a shared store (the app's database), the guard counts
  calls from every process that uses it, not only this one.
- Every read names its fields with $select, nested ones too, so nothing the app doesn't use is
  received.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Protocol

import httpx

from ..errors import ConnectorError, RateLimited, SchemaError, Unavailable
from ..http import Sleeper, retry_after_seconds
from . import odata
from .domain import GoalPlan, NewGoal, OrgUser, RoleUser, SfGoal

NAME = "successfactors"
GOAL_SELECT = "id,userId,type,flag,name,metric,category,start,due,state,stateLabel,lastModified,modifier"
USER_SELECT = "userId,firstName,lastName,displayName,title,department,division"
PLAN_SELECT = "id,name,startDate,dueDate,defaultTemplate,displayOrder"
MAX_CHAIN = 10  # deeper $expand fails with COE0046 (p.123, p.252)


class TokenProvider(Protocol):
    def token(self) -> str: ...
    def invalidate(self) -> None: ...


# Records one call in a minute window shared across processes: (now, per_minute) -> None when
# taken, else seconds until a slot frees. app.db.take_goal_call is the one the app uses.
SharedWindow = Callable[[float, int], "float | None"]


class GoalBudget:
    """Counts Goal_ calls per minute and refuses locally before the tenant budget is spent.
    Shared by every request thread in the web process, so it takes a lock. With `shared`, the
    count lives there instead (across processes), and `clock` must be wall-clock time."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic, shared: SharedWindow | None = None) -> None:
        self.per_minute = per_minute
        self.clock = clock
        self.shared = shared
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def take(self) -> None:
        if self.shared is not None:
            wait = self.shared(self.clock(), self.per_minute)
            if wait is not None:
                raise RateLimited(NAME, retry_after=wait, code="local-goal-budget")
            return
        with self._lock:
            now = self.clock()
            while self._calls and now - self._calls[0] >= 60:
                self._calls.popleft()
            if len(self._calls) >= self.per_minute:
                raise RateLimited(NAME, retry_after=60 - (now - self._calls[0]), code="local-goal-budget")
            self._calls.append(now)


def _initiatives(value: object) -> tuple[str, ...]:
    """A multi-value property arrives as a list or a comma-separated string (to confirm with Alaska)."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return tuple(s for s in (str(i).strip() for i in items) if s)


def parse_goal(d: dict, plan_id: int, initiatives_property: str | None = None) -> SfGoal:
    return SfGoal(
        plan_id=plan_id,
        id=int(d["id"]),
        user_id=str(d["userId"]),
        name=d.get("name") or "",
        metric=d.get("metric"),
        category=d.get("category"),
        start=odata.parse_date(d.get("start")),
        due=odata.parse_date(d.get("due")),
        state=d.get("state"),
        state_label=d.get("stateLabel"),
        last_modified=odata.parse_datetime(d.get("lastModified")),
        initiatives=_initiatives(d.get(initiatives_property)) if initiatives_property else (),
    )


def parse_user(d: dict, manager_id: str | None = None) -> OrgUser:
    mgr = d.get("manager")
    if isinstance(mgr, dict) and "userId" in mgr:
        manager_id = mgr["userId"]
    return OrgUser(
        user_id=str(d["userId"]),
        first_name=d.get("firstName"),
        last_name=d.get("lastName"),
        display_name=d.get("displayName"),
        title=d.get("title") or d.get("jobTitle"),
        department=d.get("department"),
        division=d.get("division"),
        manager_id=manager_id,
    )


def parse_plan(d: dict) -> GoalPlan:
    return GoalPlan(int(d["id"]), d.get("name") or "", odata.parse_date(d.get("startDate")), odata.parse_date(d.get("dueDate")), d.get("defaultTemplate"))


class SuccessFactorsClient:
    def __init__(
        self,
        http: httpx.Client,
        token_provider: TokenProvider,
        *,
        budget: GoalBudget | None = None,
        sleeper: Sleeper = time.sleep,
        page_size: int | None = None,
        max_wait_s: float = 5.0,
        retries: int = 2,
        initiatives_property: str | None = None,
        job_code_property: str = "jobCode",
        career_step_property: str | None = None,
    ) -> None:
        self.http = http
        self.tokens = token_provider
        self.budget = budget
        self.sleep = sleeper
        self.page_size = page_size
        self.max_wait_s = max_wait_s
        self.retries = retries
        self.initiatives_property = initiatives_property
        self.goal_select = f"{GOAL_SELECT},{initiatives_property}" if initiatives_property else GOAL_SELECT
        self.job_code_property = job_code_property
        self.career_step_property = career_step_property

    # -- transport --------------------------------------------------------------------------

    def _request(self, method: str, url: str, *, params: dict | None = None, json: dict | None = None, goal_call: bool = False, retry: bool = True) -> httpx.Response:
        reminted = waited = False
        attempt = 0
        while True:
            # The token first: a request that can't even get one (no session token yet, a refused
            # exchange) never reaches SuccessFactors, so it must not spend the tenant's Goal_ budget.
            headers = {"Authorization": f"Bearer {self.tokens.token()}"}
            if goal_call and self.budget is not None:
                self.budget.take()
            try:
                r = self.http.request(method, url, params=params, json=json, headers=headers)
            except httpx.TimeoutException as e:
                raise Unavailable(NAME, None, "timeout", "the request timed out") from e
            except httpx.TransportError as e:
                raise Unavailable(NAME, None, "transport", type(e).__name__) from e
            if r.is_success:
                return r
            code, _ = odata.error_code(_json(r))
            if r.status_code == 401 and not reminted:
                reminted = True
                self.tokens.invalidate()
                continue
            if r.status_code == 429:
                wait = retry_after_seconds(r, 60.0)
                if retry and not waited and wait <= self.max_wait_s:
                    waited = True
                    self.sleep(wait)
                    continue
                raise RateLimited(NAME, retry_after=wait, code=code)
            if r.status_code >= 500:
                if retry and r.status_code != 500 and attempt < self.retries:
                    attempt += 1
                    self.sleep(min(2.0**attempt, self.max_wait_s))
                    continue
                raise Unavailable(NAME, r.status_code, code, "the service returned an error")
            raise ConnectorError(NAME, r.status_code, code, "the request was refused")

    def _get_one(self, url: str, params: dict, goal_call: bool = False) -> dict | None:
        try:
            r = self._request("GET", url, params=params, goal_call=goal_call)
        except ConnectorError as e:
            if e.http_status == 404:
                return None
            raise
        return odata.entity(r.json())

    def _collection(self, url: str, params: dict, goal_call: bool = False) -> list[dict]:
        if self.page_size:
            params = {**params, "customPageSize": str(self.page_size)}
        out: list[dict] = []
        next_url: str | None = url
        next_params: dict | None = params
        while next_url:
            payload = self._request("GET", next_url, params=next_params, goal_call=goal_call).json()
            out += odata.results(payload)
            next_url, next_params = odata.next_link(payload), None  # follow __next exactly as given
            if next_url and not self._same_origin(next_url):
                raise SchemaError(NAME, None, "foreign-next-link", "a paging link pointed outside the API server")
        return out

    def _same_origin(self, url: str) -> bool:
        u = httpx.URL(url)
        if not u.is_absolute_url:
            return True
        base = self.http.base_url
        return (u.scheme, u.host, u.port) == (base.scheme, base.host, base.port)

    # -- goals -------------------------------------------------------------------------------

    def plans(self) -> list[GoalPlan]:
        rows = self._collection("/odata/v2/GoalPlanTemplate", {"$format": "json", "$select": PLAN_SELECT})
        return [parse_plan(d) for d in rows]

    def default_plan_id(self) -> int:
        r = self._request("GET", "/odata/v2/getDefaultGoalPlanTemplateId", params={"$format": "json"})
        return int(odata.scalar(r.json()))

    def goals(self, plan_id: int, user_id: str) -> list[SfGoal]:
        _check_user(user_id)
        rows = self._collection(
            f"/odata/v2/Goal_{int(plan_id)}",
            {"$format": "json", "$filter": f"userId eq {odata.quote(user_id)}", "$select": self.goal_select},
            goal_call=True,
        )
        return [parse_goal(d, plan_id, self.initiatives_property) for d in rows]

    def goal(self, plan_id: int, goal_id: int) -> SfGoal | None:
        d = self._get_one(f"/odata/v2/Goal_{int(plan_id)}({int(goal_id)}L)", {"$format": "json", "$select": self.goal_select}, goal_call=True)
        return parse_goal(d, plan_id, self.initiatives_property) if d else None

    def create_goal(self, plan_id: int, new: NewGoal) -> SfGoal:
        """Insert, never upsert (upsert hides per-record failures behind HTTP 200, p.150) and never
        retried (a retry can create a duplicate, p.269)."""
        _check_user(new.user_id)
        body = {
            "userId": new.user_id,
            "type": "user",
            "name": new.name,
            "metric": new.metric,
            "category": new.category,
            "start": odata.to_odata_date(new.start) if new.start else None,
            "due": odata.to_odata_date(new.due),
            "state": new.state,
        }
        r = self._request("POST", f"/odata/v2/Goal_{int(plan_id)}", params={"$format": "json"}, json=body, goal_call=True, retry=False)
        return parse_goal(odata.entity(r.json()), plan_id)

    # -- people ------------------------------------------------------------------------------

    def user(self, user_id: str) -> OrgUser | None:
        _check_user(user_id)
        d = self._get_one(
            f"/odata/v2/User({odata.quote(user_id)})",
            {"$format": "json", "$select": f"{USER_SELECT},manager/userId", "$expand": "manager"},
        )
        return parse_user(d) if d else None

    def role_user(self, user_id: str) -> RoleUser | None:
        """Title, department, job code and career step of the person, for the role card and the role
        match. Its own $select; the property names for the last two are configuration (to confirm with
        Alaska), and career step is not requested at all when its property is none."""
        _check_user(user_id)
        fields = ["userId", "title", "department", self.job_code_property, *([self.career_step_property] if self.career_step_property else [])]
        d = self._get_one(f"/odata/v2/User({odata.quote(user_id)})", {"$format": "json", "$select": ",".join(fields)})
        if not d:
            return None
        return RoleUser(
            title=_text(d.get("title") or d.get("jobTitle")),
            department=_text(d.get("department")),
            job_code=_text(d.get(self.job_code_property)),
            career_step=_text(d.get(self.career_step_property)) if self.career_step_property else None,
        )

    def manager_chain(self, user_id: str, depth: int = MAX_CHAIN) -> list[OrgUser]:
        """Everyone above the person, nearest first, in one call ($expand=manager/manager/...).
        Expanded results include active users only (p.493-494), so an inactive manager ends the chain."""
        _check_user(user_id)
        depth = max(1, min(depth, MAX_CHAIN))
        d = self._get_one(
            f"/odata/v2/User({odata.quote(user_id)})",
            {"$format": "json", "$select": chain_select(depth), "$expand": "/".join(["manager"] * depth)},
        )
        chain: list[OrgUser] = []
        node = d.get("manager") if d else None
        while isinstance(node, dict) and "userId" in node:
            chain.append(parse_user(node))
            node = node.get("manager")
        return chain

    def direct_reports(self, user_id: str) -> list[OrgUser]:
        _check_user(user_id)
        rows = self._collection("/odata/v2/User", {"$format": "json", "$filter": f"manager/userId eq {odata.quote(user_id)}", "$select": USER_SELECT})
        return [parse_user(d, manager_id=user_id) for d in rows]


def chain_select(depth: int) -> str:
    """$select for the manager chain: the person's userId, then each manager's USER_SELECT fields
    through the expand ("manager/userId", "manager/manager/userId", ...). parse_user reads no more."""
    fields = USER_SELECT.split(",")
    return ",".join(["userId", *("manager/" * level + f for level in range(1, depth + 1) for f in fields)])


def _text(value: object) -> str | None:
    return str(value).strip() or None if value is not None else None


def _check_user(user_id: str) -> None:
    if not odata.USER_ID.match(user_id):
        raise ConnectorError(NAME, None, "bad-user-id", "not a SuccessFactors user id")


def _json(r: httpx.Response) -> object:
    try:
        return r.json()
    except ValueError:
        return None
