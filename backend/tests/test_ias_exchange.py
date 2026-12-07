"""The IAS token exchange and the fake IAS: the request we send, and what we do with every answer.

The fake IAS only proves we match our own reading of SAP's docs (ias_fake.py's TODO). Nothing here
touches the network."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives import hashes

from app.connectors.errors import ConnectorConfigError, ConnectorError, Unavailable
from app.connectors.successfactors.ias_exchange import (
    CLIENT_ASSERTION_TYPE,
    JWT_BEARER,
    RESOURCE_PREFIX,
    IasClient,
    b64url_decode,
    client_assertion,
    exchange,
    jwt_claims,
    load_private_key,
    sign_jwt,
)
from app.sfpoc import fakes


@pytest.fixture
def world():
    return fakes.make_world()


@pytest.fixture
def ias(world) -> IasClient:
    return IasClient(fakes.IAS_URL, fakes.CLIENT_ID, world.key, fakes.DEPENDENCY, key_id="k1")


def form_of(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}


def user_token(world, subject: str = fakes.SUBJECT, **kw) -> str:
    return world.ias.id_token_for(subject, fakes.CLIENT_ID, **kw)


# -- the request we send ------------------------------------------------------------------------

def test_the_exchange_sends_the_documented_jwt_bearer_request(world, ias):
    token = user_token(world)
    got = exchange(world.ias_http, ias, token)
    (req,) = world.ias.requests
    assert req.method == "POST" and str(req.url) == f"{fakes.IAS_URL}/oauth2/token"
    assert req.headers["content-type"] == "application/x-www-form-urlencoded"
    form = form_of(req)
    assert form["grant_type"] == JWT_BEARER == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert form["assertion"] == token
    assert form["resource"] == f"urn:sap:identity:application:provider:name:{fakes.DEPENDENCY}"
    assert form["client_id"] == fakes.CLIENT_ID
    assert form["client_assertion_type"] == CLIENT_ASSERTION_TYPE == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
    assert set(form) == {"grant_type", "assertion", "resource", "client_id", "client_assertion_type", "client_assertion"}  # no client_secret, nothing else
    claims = jwt_claims(got.access_token)  # a JWT, as Access Token Format = JWT gives
    assert claims["sub"] == fakes.SUBJECT and claims["aud"] == fakes.DEPENDENCY and claims["azp"] == fakes.CLIENT_ID
    assert got.expires_in == 3600 and got.jwt_lifetime_s == 3600 and 3590 < got.lifetime_s <= 3600
    assert world.ias.issued[got.access_token] == fakes.USER_ID


def test_the_client_assertion_is_a_private_key_jwt_signed_with_rs256(world, ias):
    assertion = client_assertion(ias, now=lambda: 1_000_000)
    head, body, sig = assertion.split(".")
    assert json.loads(b64url_decode(head)) == {"alg": "RS256", "typ": "JWT", "kid": "k1"}
    claims = jwt_claims(assertion)
    assert claims["iss"] == claims["sub"] == fakes.CLIENT_ID
    assert claims["aud"] == f"{fakes.IAS_URL}/oauth2/token"  # the token endpoint (see ias_exchange.client_assertion)
    assert (claims["iat"], claims["nbf"], claims["exp"]) == (1_000_000, 999_995, 1_000_060) and len(claims["jti"]) == 32
    world.key.public_key().verify(b64url_decode(sig), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())  # raises if wrong
    assert jwt_claims(client_assertion(ias))["jti"] != claims["jti"]  # fresh every time


def test_no_secret_is_sent_and_a_fake_that_sees_one_refuses_it(world, ias):
    exchange(world.ias_http, ias, user_token(world))
    assert "secret" not in world.ias.requests[0].content.decode().lower()
    # The fake refuses a client_secret outright (the plan: private-key JWT, never a secret).
    form = {"grant_type": JWT_BEARER, "client_id": fakes.CLIENT_ID, "client_secret": "x"}
    r = world.ias_http.post(f"{fakes.IAS_URL}/oauth2/token", data=form)
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"


def test_the_private_key_is_read_from_a_file_and_only_a_good_rsa_key_is_taken(tmp_path, world):
    path = tmp_path / "k.pem"
    path.write_bytes(world.pem())
    assert load_private_key(path).key_size == 2048
    for bad in (None, tmp_path / "missing.pem"):
        with pytest.raises(ConnectorConfigError, match="can't be read"):
            load_private_key(bad)
    path.write_text("not a key")
    with pytest.raises(ConnectorConfigError, match="can't be read"):
        load_private_key(path)
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    from cryptography.hazmat.primitives import serialization

    path.write_bytes(small.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with pytest.raises(ConnectorConfigError, match="2048"):
        load_private_key(path)
    # An error never carries the file's content.
    path.write_text("-----BEGIN PRIVATE KEY-----\nCANARYkeybody\n-----END PRIVATE KEY-----\n")
    with pytest.raises(ConnectorConfigError) as e:
        load_private_key(path)
    assert "CANARYkeybody" not in str(e.value) and "CANARYkeybody" not in repr(e.value.__cause__)


# -- what we do with each answer ----------------------------------------------------------------

def test_an_opaque_access_token_is_refused_with_the_fix_named():
    w = fakes.make_world(opaque_access_tokens=True)
    ias = IasClient(fakes.IAS_URL, fakes.CLIENT_ID, w.key, fakes.DEPENDENCY)
    with pytest.raises(ConnectorError) as e:
        exchange(w.ias_http, ias, user_token(w))
    assert e.value.code == "not-jwt" and "Access Token Format = JWT" in e.value.message
    assert list(w.ias.issued)[0] not in str(e.value)


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ({"error": "invalid_grant", "error_description": "CANARYfreetext"}, "invalid_grant"),
        ({"error": "CANARYcode"}, "unknown"),
        ("<html>CANARYhtml</html>", "unknown"),
    ],
)
def test_a_refusal_carries_only_a_known_oauth_error_code(world, ias, reply, code):
    world.ias.inject("/oauth2/token", httpx.Response(400, json=reply) if isinstance(reply, dict) else httpx.Response(400, text=reply))
    with pytest.raises(ConnectorError) as e:
        exchange(world.ias_http, ias, user_token(world))
    assert e.value.code == code and e.value.http_status == 400 and not isinstance(e.value, Unavailable)
    assert "CANARY" not in str(e.value)


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(200, json={"token_type": "Bearer", "expires_in": 60}),  # no access_token
        httpx.Response(200, json={"access_token": "", "token_type": "Bearer"}),
        httpx.Response(200, json=["x"]),
        httpx.Response(200, text="not json"),
    ],
)
def test_a_reply_without_an_access_token_is_refused(world, ias, bad):
    world.ias.inject("/oauth2/token", bad)
    with pytest.raises(ConnectorError) as e:
        exchange(world.ias_http, ias, user_token(world))
    assert e.value.code == "no-token"


def test_a_token_type_other_than_bearer_is_refused(world, ias):
    jwt = sign_jwt(world.key, {"exp": 9_999_999_999})
    world.ias.inject("/oauth2/token", httpx.Response(200, json={"access_token": jwt, "token_type": "mac"}))
    with pytest.raises(ConnectorError) as e:
        exchange(world.ias_http, ias, user_token(world))
    assert e.value.code == "bad-token-type"


def test_server_errors_and_a_dead_network_are_unavailable_not_refusals(world, ias):
    world.ias.inject("/oauth2/token", httpx.Response(503, text="CANARYbody"))
    with pytest.raises(Unavailable) as e:
        exchange(world.ias_http, ias, user_token(world))
    assert e.value.code == "token-server-error" and "CANARY" not in str(e.value)

    def boom(request):
        raise httpx.ConnectError("CANARYhost")

    dead = httpx.Client(transport=httpx.MockTransport(boom))
    with pytest.raises(Unavailable) as e2:
        exchange(dead, ias, "x")
    assert e2.value.code == "token-transport" and "CANARY" not in str(e2.value)

    def slow(request):
        raise httpx.ReadTimeout("CANARYslow")

    with pytest.raises(Unavailable) as e3:
        exchange(httpx.Client(transport=httpx.MockTransport(slow)), ias, "x")
    assert e3.value.code == "token-timeout"


def test_the_trusted_lifetime_is_the_shorter_of_expires_in_and_the_jwt_exp(world, ias):
    now = 1_700_000_000
    jwt = sign_jwt(world.key, {"iat": now, "exp": now + 600})  # the token says 10 minutes ...
    world.ias.inject("/oauth2/token", httpx.Response(200, json={"access_token": jwt, "token_type": "Bearer", "expires_in": 3600}))  # ... IAS says an hour
    got = exchange(world.ias_http, ias, user_token(world), now=lambda: now)
    assert (got.expires_in, got.jwt_lifetime_s, got.lifetime_s) == (3600, 600, 600)
    jwt3 = sign_jwt(world.key, {"iat": now, "exp": now + 3600})  # the token says an hour ...
    world.ias.inject("/oauth2/token", httpx.Response(200, json={"access_token": jwt3, "token_type": "Bearer", "expires_in": 120}))  # ... IAS says 2 minutes
    got3 = exchange(world.ias_http, ias, user_token(world), now=lambda: now)
    assert (got3.expires_in, got3.jwt_lifetime_s, got3.lifetime_s) == (120, 3600, 120)  # the shorter wins either way round
    jwt2 = sign_jwt(world.key, {"sub": "x"})  # no exp, no iat
    world.ias.inject("/oauth2/token", httpx.Response(200, json={"access_token": jwt2, "token_type": "bearer"}))
    got2 = exchange(world.ias_http, ias, user_token(world))
    assert (got2.expires_in, got2.jwt_lifetime_s, got2.lifetime_s) == (None, None, None)


def test_the_token_never_appears_in_a_repr(world, ias):
    got = exchange(world.ias_http, ias, user_token(world))
    assert got.access_token not in repr(got) and got.access_token not in str(got)
    assert "BEGIN" not in repr(ias) and world.pem().decode().splitlines()[1] not in repr(ias)
    assert fakes.CLIENT_ID not in repr(ias)


# -- the fake IAS refuses what the docs say it should --------------------------------------------

def test_the_fake_ias_refuses_a_bad_exchange(world, ias):
    from dataclasses import replace

    def refused(client: IasClient, token: str) -> str:
        with pytest.raises(ConnectorError) as e:
            exchange(world.ias_http, client, token)
        return e.value.code

    good = user_token(world)
    assert refused(replace(ias, dependency_name="NOT_A_DEPENDENCY"), good) == "invalid_target"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert refused(replace(ias, key=other), good) == "invalid_client"  # signed with a key IAS doesn't know
    assert refused(ias, "not-a-token") == "invalid_grant"
    assert refused(ias, user_token(world, ttl_s=-10)) == "invalid_grant"  # expired
    assert refused(ias, user_token(world, subject="someone-else")) == "invalid_grant"  # no such user
    forged = sign_jwt(rsa.generate_private_key(public_exponent=65537, key_size=2048), {"iss": fakes.IAS_URL, "sub": fakes.SUBJECT, "aud": fakes.CLIENT_ID, "exp": 9_999_999_999})
    assert refused(ias, forged) == "invalid_grant"  # not signed by this IAS


def test_the_fake_ias_refuses_a_client_assertion_for_another_audience_or_client(world, ias):
    now = 1_900_000_000
    base = {"iss": fakes.CLIENT_ID, "sub": fakes.CLIENT_ID, "aud": f"{fakes.IAS_URL}/oauth2/token", "jti": "j", "iat": now, "exp": now + 60}

    def code_for(**override) -> str:
        claims = {**base, **override, "jti": f"j-{len(world.ias.requests)}"}
        form = {"grant_type": JWT_BEARER, "assertion": user_token(world), "resource": ias.resource, "client_id": fakes.CLIENT_ID, "client_assertion_type": CLIENT_ASSERTION_TYPE, "client_assertion": sign_jwt(world.key, claims)}
        r = world.ias_http.post(f"{fakes.IAS_URL}/oauth2/token", data=form)
        return r.json().get("error", "ok")

    assert code_for() == "ok"  # the control: unchanged claims are accepted, so each refusal below is for its own change
    assert code_for(aud="https://elsewhere.invalid") == "invalid_client"
    assert code_for(aud=fakes.IAS_URL) == "invalid_client"  # the tenant URL alone isn't accepted: only the token endpoint
    assert code_for(iss="someone-else") == "invalid_client"
    assert code_for(sub="someone-else") == "invalid_client"
    assert code_for(exp=1) == "invalid_client"  # long expired
    assert code_for(exp=now + 100000) == "invalid_client"  # lives too long


def test_a_client_assertion_cannot_be_replayed(world, ias):
    exchange(world.ias_http, ias, user_token(world))
    form = form_of(world.ias.requests[0])
    r = world.ias_http.post(f"{fakes.IAS_URL}/oauth2/token", data=form)  # the same bytes again
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"


def test_the_fake_ias_wants_a_form_post_and_a_confidential_client(world, ias):
    r = world.ias_http.post(f"{fakes.IAS_URL}/oauth2/token", json={"grant_type": JWT_BEARER})
    assert r.status_code == 400
    assert world.ias_http.get(f"{fakes.IAS_URL}/oauth2/token").status_code == 404


def test_resource_prefix_is_the_documented_urn():
    assert RESOURCE_PREFIX == "urn:sap:identity:application:provider:name:"
