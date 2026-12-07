"""The POC's in-process world for `sf:poc --fake` and its tests: a fake IAS and a fake SuccessFactors
OData that accepts the tokens that IAS issued. Both only prove we match our own reading of SAP's docs
(see ias_fake.py's TODO)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from ..connectors.successfactors.fake import FakeSuccessFactors, _err
from ..connectors.successfactors.ias_fake import FakeIas, FakeIasClient
from ..connectors.successfactors.signing import RemoteRsaSha256Key, SigningKey, self_signed_certificate

IAS_URL = "https://poc-fake.accounts.mock.invalid"
SF_HOST = "api-poc-fake.mock.invalid"
CLIENT_ID = "poc-fake-client"
LOGIN_CLIENT_ID = "poc-fake-login"  # a separate public test application (PKCE only)
DEPENDENCY = "SUCCESSFACTORS_POC"
SUBJECT = "poc-ias-subject"
NON_PILOT_SUBJECT = "poc-outside-pilot"  # can sign in; the exchange refuses (the fake says invalid_grant: the real code is to be found)
USER_ID = "noor"
PLAN_ID = 7
RESTRICTED_FIELD = "salary"  # the fake's role may not read this: 403
_DELETE = re.compile(r"^/odata/v2/Goal_(\d+)\((\d+)L\)$")
KEY_ID = "https://poc-fake.vault.mock.invalid/keys/sf-poc/0123456789abcdef"
STATES = {"On Track", "Behind", "Not Started", "Completed", "Deprioritized", "Cancelled"}
FLOWS = ("saml-keyvault", "ias")




def _auth_ok(fake: FakeSuccessFactors, request: httpx.Request) -> str | None:
    return fake.tokens.get(request.headers.get("Authorization", "").removeprefix("Bearer ").strip())


class PocFakeSuccessFactors(FakeSuccessFactors):
    """The existing fake plus what the evidence commands need, kept THIN. It proves our assumptions only:

    TODO(first real response): adjust every one of these to what preview really does: the $metadata
    document's shape and URL, MaxLength values, how a goal create reports a too-long value or a bad enum, the
    MERGE/upsert/$batch reply shapes, the sensitive entities' names and answers, the invented rate-limit headers,
    and whether `teamMembersSize` is a User property at all.

    `limit_unit` = what MaxLength counts (characters | bytes); `over_limit` = what a too-long value does
    (reject | truncate: the silent kind, SAP KBA 3785922)."""

    requests: list[httpx.Request]

    def __init__(self, *, limit_unit: str = "characters", over_limit: str = "reject", **kw) -> None:
        super().__init__(**kw)
        self.requests = []
        self.limit_unit, self.over_limit = limit_unit, over_limit
        self.max_lengths = {"name": 500, "metric": 1000}
        self.leak = False  # a test hook: the role CAN read the race field
        # the test user gets two direct reports, so the downward query and teamMembersSize have something to count
        for extra in ("poc-report-1", "poc-report-2"):
            self.users[extra] = {"userId": extra, "firstName": "Report", "lastName": extra[-1], "managerId": USER_ID}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        resp = self._dispatch(request)
        resp.headers["x-fake-ratelimit-remaining"] = "49"  # TODO(first real response): invented, to exercise the limitations capture
        resp.headers["dataserviceversion"] = "2.0"
        resp.headers["set-cookie"] = "JSESSIONID=CANARYcookie; Path=/"  # a real service sets cookies: they must never reach the evidence folder
        return resp

    # -- length and enum rules for a goal write ---------------------------------------------------------

    def _size(self, value: str) -> int:
        return len(value.encode("utf-8")) if self.limit_unit == "bytes" else len(value)

    def _check_fields(self, body: dict) -> httpx.Response | None:
        """Applies the length and enum rules IN PLACE. A refusal, or None."""
        if "state" in body and body["state"] not in STATES:
            return _err(400, "COE0018", "Invalid value for property state.")
        for name, limit in self.max_lengths.items():
            v = body.get(name)
            if isinstance(v, str) and self._size(v) > limit:
                if self.over_limit == "reject":
                    return _err(400, "COE0021", f"Property {name} is longer than {limit}.")
                body[name] = v.encode("utf-8")[:limit].decode("utf-8", errors="ignore") if self.limit_unit == "bytes" else v[:limit]
        return None

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for i, (method, needle, response) in enumerate(self._faults):  # injected faults first, as the base class does
            if method == request.method and needle in path:
                del self._faults[i]
                return response
        needs_auth = path != "/oauth/token"
        caller = _auth_ok(self, request) if needs_auth else None
        if needs_auth and caller is None:
            return _err(401, "LGN0007", "Invalid or expired access token.", "LGN_ERROR")
        if request.method == "GET" and path == "/odata/v2/$metadata":
            return httpx.Response(200, content=self._metadata().encode(), headers={"content-type": "application/xml"})
        if request.method == "POST" and path == "/odata/v2/$batch":
            return self._batch(request)
        if request.method == "POST" and path == "/odata/v2/upsert":
            return self._upsert(caller, request)
        if request.method == "POST" and request.headers.get("x-http-method") == "MERGE" and (m := re.match(r"^/odata/v2/Goal_(\d+)\((\d+)L\)$", path)):
            return self._merge(caller, int(m.group(1)), int(m.group(2)), json.loads(request.content or b"{}"))
        if request.method == "POST" and (m := re.match(r"^/odata/v2/Goal_(\d+)$", path)):
            body = json.loads(request.content or b"{}")
            if (bad := self._check_fields(body)) is not None:
                return bad
            return super().__call__(httpx.Request("POST", request.url, headers={k: v for k, v in request.headers.items() if k.lower() != "content-length"}, content=json.dumps(body).encode()))
        if request.method == "DELETE" and (m := _DELETE.match(path)):
            plan, goal_id = int(m.group(1)), int(m.group(2))
            goal = next((g for g in self.goals.get(plan, []) if int(g["id"]) == goal_id), None)
            if goal is None or goal["userId"] != caller:
                return _err(404, "COE0028", "Entity not found.")
            self.goals[plan].remove(goal)
            return httpx.Response(200, json={"d": {"status": "OK"}})
        if request.method == "GET":
            sensitive = self._sensitive(path, request)
            if sensitive is not None:
                return sensitive
            if RESTRICTED_FIELD in request.url.params.get("$select", "").split(","):
                return _err(403, "COE0001", "NotAuthorized", "COE_NOT_AUTHORIZED")
        return super().__call__(request)

    def _user_one(self, user_id: str, params: dict) -> httpx.Response:
        sel = params.get("$select", "")
        wants = "teamMembersSize" in sel.split(",")
        if wants:
            params = {**params, "$select": ",".join(x for x in sel.split(",") if x != "teamMembersSize") or "userId"}
        r = super()._user_one(user_id, params)
        if wants and r.status_code == 200:
            body = r.json()
            body["d"]["teamMembersSize"] = sum(1 for u in self.users.values() if u.get("managerId") == user_id)
            return httpx.Response(200, json=body)
        return r

    # -- write operations ---------------------------------------------------------------------------------

    def _merge(self, caller: str, plan: int, goal_id: int, body: dict) -> httpx.Response:
        goal = next((g for g in self.goals.get(plan, []) if int(g["id"]) == goal_id), None)
        if goal is None or goal["userId"] != caller:
            return _err(404, "COE0028", "Entity not found.")
        if (bad := self._check_fields(body)) is not None:
            return bad
        goal.update({k: v for k, v in body.items() if k not in ("id", "userId", "__metadata")})
        goal["modifier"] = caller
        return httpx.Response(204)

    def _upsert(self, caller: str, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        m = re.match(r"^Goal_(\d+)\((\d+)L\)$", str((body.get("__metadata") or {}).get("uri", "")))
        if not m:
            return _err(400, "COE0018", "Unsupported upsert target.")
        r = self._merge(caller, int(m.group(1)), int(m.group(2)), {k: v for k, v in body.items() if k != "__metadata"})
        status = "OK" if r.status_code < 300 else "ERROR"
        # Like SuccessFactors: HTTP 200 with the outcome per record in the body
        return httpx.Response(200, json={"d": [{"key": f"Goal_{m.group(1)}/id={m.group(2)}L", "status": status, "editStatus": "UPSERTED" if status == "OK" else None, "message": None, "index": 0, "httpCode": 200 if status == "OK" else r.status_code}]})

    def _batch(self, request: httpx.Request) -> httpx.Response:
        text = request.content.decode()
        boundary = re.search(r"boundary=([^\s;]+)", request.headers.get("content-type", ""))
        if not boundary:
            return _err(400, "COE0018", "No boundary.")
        parts = []
        for line in re.findall(r"^GET (\S+) HTTP/1\.1", text, flags=re.M):
            sub = httpx.Request("GET", f"{self.base_url}/odata/v2/{line}", headers={"Authorization": request.headers.get("Authorization", "")})
            r = self._dispatch(sub)
            parts.append(f"--batch_resp\r\nContent-Type: application/http\r\n\r\nHTTP/1.1 {r.status_code} OK\r\nContent-Type: application/json\r\n\r\n{r.text}\r\n")
        return httpx.Response(200, content=("".join(parts) + "--batch_resp--\r\n").encode(), headers={"content-type": "multipart/mixed; boundary=batch_resp"})

    # -- $metadata and the sensitive entities ----------------------------------------------------------------

    def _metadata(self) -> str:
        def props(rows: list[tuple[str, str, int | None]]) -> str:
            return "".join(f'<Property Name="{n}" Type="{t}" Nullable="true"' + (f' MaxLength="{m}"' if m else "") + "/>" for n, t, m in rows)

        goal = [("id", "Edm.Int64", None), ("userId", "Edm.String", 100), ("type", "Edm.String", 40), ("flag", "Edm.Int32", None), ("name", "Edm.String", self.max_lengths["name"]), ("metric", "Edm.String", self.max_lengths["metric"]),
                ("category", "Edm.String", 255), ("start", "Edm.DateTime", None), ("due", "Edm.DateTime", None), ("state", "Edm.String", 255), ("stateLabel", "Edm.String", 255), ("lastModified", "Edm.DateTimeOffset", None), ("modifier", "Edm.String", 100)]
        user = [("userId", "Edm.String", 100), ("firstName", "Edm.String", 128), ("lastName", "Edm.String", 128), ("displayName", "Edm.String", 256), ("title", "Edm.String", 256), ("department", "Edm.String", 256), ("division", "Edm.String", 256), ("teamMembersSize", "Edm.Int32", None)]
        sens = {"EmpPayCompRecurring": ["userId", "paycompvalue"], "PerGlobalInfoUSA": ["personIdExternal", "race1"], "PerPersonal": ["personIdExternal", "gender"], "FormContent": ["formDataId", "rating"]}
        extra = "".join(f'<EntityType Name="{n}">' + props([(f, "Edm.String", None) for f in fs]) + "</EntityType>" for n, fs in sens.items())
        plans = "".join(f'<EntityType Name="Goal_{p}">{props(goal)}</EntityType>' for p in self.goals)
        return (
            '<?xml version="1.0" encoding="utf-8"?><edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx"><edmx:DataServices>'
            f'<Schema Namespace="SFOData" xmlns="http://schemas.microsoft.com/ado/2008/09/edm">{plans}<EntityType Name="User">{props(user)}</EntityType>{extra}</Schema></edmx:DataServices></edmx:Edmx>'
        )

    def _sensitive(self, path: str, request: httpx.Request) -> httpx.Response | None:
        entity = path.rsplit("/", 1)[-1]
        if entity == "EmpPayCompRecurring":
            return _err(403, "COE0001", "NotAuthorized", "COE_NOT_AUTHORIZED")
        if entity == "FormContent":
            return _err(404, "COE0028", "Entity not found.")
        if entity == "PerGlobalInfoUSA":
            return httpx.Response(200, json={"d": {"results": [{"userId": USER_ID, "race1": "CANARYrace" if self.leak else ""}]}})
        if entity == "PerPersonal":
            return httpx.Response(200, json={"d": {"results": [{"userId": USER_ID, "gender": "F"}]}})
        return None


@dataclass
class FakeWorld:
    ias: FakeIas | None
    sf: PocFakeSuccessFactors
    key: rsa.RSAPrivateKey
    ias_http: httpx.Client | None
    sf_http: httpx.Client
    flow: str = "ias"
    signing_key: SigningKey | None = None  # saml-keyvault: a local stand-in for the Key Vault key

    def pem(self) -> bytes:
        return self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

    def browser(self, deliver: Callable[[str], object], subjects: tuple[str, ...] = (SUBJECT, NON_PILOT_SUBJECT)) -> Callable[[str], bool]:
        """A stand-in browser: 'signs in' as the first subject (then the next, for a second sign-in) and
        delivers the redirect to the CLI's loopback listener with `deliver(url)`. Returns the opener to hand to the CLI."""
        queue = list(subjects)
        assert self.ias is not None

        def open_(authorize_url: str) -> bool:
            deliver(self.ias.complete_login(authorize_url, queue.pop(0) if len(queue) > 1 else queue[0]))
            return True

        return open_


def make_world(*, flow: str = "ias", opaque_access_tokens: bool = False, redirect_port: int = 8765, **sf_kw) -> FakeWorld:
    assert flow in FLOWS
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ias = None
    cert = b""
    signing_key = None
    if flow == "ias":
        ias = FakeIas(
            tenant_url=IAS_URL,
            clients=[
                FakeIasClient(CLIENT_ID, key.public_key(), (f"http://localhost:{redirect_port}/callback",)),
                FakeIasClient(LOGIN_CLIENT_ID, None, (f"http://localhost:{redirect_port}/callback",)),
            ],
            dependencies={DEPENDENCY},
            users={SUBJECT: USER_ID},
            non_pilot={NON_PILOT_SUBJECT},
            opaque_access_tokens=opaque_access_tokens,
        )
    else:
        # A local stand-in for Key Vault: the same adapter class, signing with a key this process holds. Only for the fake.
        remote = RemoteRsaSha256Key(key.public_key(), lambda digest: key.sign(digest, asym_padding.PKCS1v15(), Prehashed(hashes.SHA256())))
        cert = self_signed_certificate(remote, "sf-poc-fake", days=30)
        signing_key = SigningKey(remote, cert)
    sf = PocFakeSuccessFactors(base_url=f"https://{SF_HOST}", cert_pem=cert, company_id="POCCO", client_id=CLIENT_ID, **sf_kw)
    if ias is not None:
        sf.tokens = ias.issued  # SuccessFactors accepts what this IAS issued, and nothing else
    return FakeWorld(
        ias, sf, key,
        httpx.Client(transport=httpx.MockTransport(ias)) if ias is not None else None,
        httpx.Client(transport=httpx.MockTransport(sf), headers={"Accept": "application/json"}),
        flow, signing_key,
    )


SENSITIVE_TOML = (
    '[[sensitive]]\nlabel = "compensation"\npath = "/odata/v2/EmpPayCompRecurring?$filter=userId eq \'{user_id}\'"\nfield = "paycompvalue"\n\n'
    '[[sensitive]]\nlabel = "past performance"\npath = "/odata/v2/FormContent"\nfield = "rating"\n\n'
    '[[sensitive]]\nlabel = "race"\npath = "/odata/v2/PerGlobalInfoUSA?$filter=userId eq \'{user_id}\'"\nfield = "race1"\n\n'
    '[[sensitive]]\nlabel = "ethnicity"\npath = "/odata/v2/PerPersonal?$filter=userId eq \'{user_id}\'"\nfield = "ethnicity"\n'
)


def write_config(world: FakeWorld, folder: Path, port: int = 8765) -> Path:
    """A real sf-poc.toml (and key or certificate file) for the fake world, so --fake runs the real config loader."""
    common = f'token_flow = "{world.flow}"\nsf_api_host = "{SF_HOST}"\ncompany_id = "POCCO"\nuser_id = "{USER_ID}"\ntest_goal_plan_id = {PLAN_ID}\nclient_id = "{CLIENT_ID}"\nevidence_dir = "evidence"\n'
    if world.flow == "ias":
        (folder / "poc-fake.pem").write_bytes(world.pem())
        flow_part = f'ias_url = "{IAS_URL}"\nprivate_key_path = "poc-fake.pem"\ndependency_name = "{DEPENDENCY}"\n'
    else:
        assert world.signing_key is not None
        (folder / "poc-fake-cert.pem").write_bytes(world.signing_key.cert_pem)
        flow_part = f'keyvault_key_id = "{KEY_ID}"\ncert_path = "poc-fake-cert.pem"\nsaml_issuer = "sf-poc-fake"\nsaml_audience = "www.successfactors.com"\n'
    path = folder / "sf-poc.toml"
    path.write_text(
        common + flow_part + f'\n[login]\nport = {port}\n\n[probe]\npath = "/odata/v2/User(\'{{user_id}}\')"\nfield = "{RESTRICTED_FIELD}"\n\n' + SENSITIVE_TOML,
        encoding="utf-8",
    )
    return path
