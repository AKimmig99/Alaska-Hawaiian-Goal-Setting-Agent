"""Passwordless (Entra) login to Azure SQL (app/db_auth.py). A fake credential stands in for WorkloadIdentityCredential: Azure SQL Edge can't
do Entra, so the real login is proved in scratch (deploy/scratch/ENTRA-SQL-RUNBOOK.md); these tests prove everything on this side of it:
the token is fetched for each new connection, on the right scope, and reaches ODBC in the struct msodbcsql wants; nothing secret is
accepted, stored or logged."""

from __future__ import annotations

import logging
import struct
import traceback

import pytest
from sqlalchemy.engine import make_url

from app import db
from app.db_auth import (
    SQL_COPT_SS_ACCESS_TOKEN,
    SQL_SCOPE,
    DbAuthError,
    auth_mode,
    check_entra_url,
    entra_connect,
    parse_odbc,
    token_struct,
)
from app.secret_files import SecretConfigError
from app.settings import Settings

CANARY = "CANARYtoken.eyJhbGciOi.7c2d91"
URL = "mssql+pyodbc://@sql.example.database.windows.net:1433/goalcoach?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes&TrustServerCertificate=no"
CSTR = "DRIVER={ODBC Driver 18 for SQL Server};Server=sql.example.database.windows.net,1433;Database=goalcoach;Encrypt=yes;Trusted_Connection=Yes;"


class Token:
    def __init__(self, token: str) -> None:
        self.token = token


class FakeCredential:
    """Records every request; hands out a different token each time (as a refreshed one would be)."""

    def __init__(self) -> None:
        self.scopes: list[tuple] = []

    def get_token(self, *scopes, **kwargs):
        self.scopes.append(scopes)
        return Token(f"{CANARY}.{len(self.scopes)}")


# -- the settings ----------------------------------------------------------------------------------------------------------


def test_the_auth_mode_is_password_unless_entra_is_asked_for():
    assert auth_mode({}) == "password" and auth_mode({"GOAL_COACH_DB_AUTH": " Entra "}) == "entra"
    with pytest.raises(DbAuthError, match="GOAL_COACH_DB_AUTH"):
        auth_mode({"GOAL_COACH_DB_AUTH": "kerberos"})


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server", "must not carry"),
        ("mssql+pyodbc://app@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server", "must not carry"),
        ("mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&UID=app", "must not set uid"),
        ("mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&PWD=x", "must not set pwd"),
        ("mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&Authentication=ActiveDirectoryPassword", "authentication"),
        ("mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=no", "Encrypt=yes"),
        ("mssql+pymssql://@h:1433/db", r"mssql\+pyodbc"),
        ("sqlite:///x.db", r"mssql\+pyodbc"),
    ],
)
def test_an_entra_url_with_a_password_or_anything_a_token_cant_be_combined_with_is_refused_without_echoing_it(url, match):
    with pytest.raises(DbAuthError, match=match) as e:
        check_entra_url(make_url(url))
    assert "s3cret" not in str(e.value)


def test_make_engine_refuses_entra_with_a_password_in_the_url():
    with pytest.raises(DbAuthError):
        db.make_engine("mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server", auth="entra")


def test_settings_refuse_entra_with_a_password_and_accept_a_plain_url_in_every_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("GOAL_COACH_AUTO_MIGRATE", raising=False)
    env = {"GOAL_COACH_ENV": "production", "GOAL_COACH_DB_AUTH": "entra"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    # no secret in an Entra URL: a plain setting is fine even in production, where a password URL may only be a file
    monkeypatch.setenv("GOAL_COACH_DB_URL", URL)
    assert Settings().db_url == URL and Settings().db_auth == "entra"
    # ... a ConfigMap-style file works too
    monkeypatch.delenv("GOAL_COACH_DB_URL")
    f = tmp_path / "db-url"
    f.write_text(URL + "\n")
    monkeypatch.setenv("GOAL_COACH_DB_URL_FILE", str(f))
    assert Settings().db_url == URL
    # ... both set is refused, as ever
    monkeypatch.setenv("GOAL_COACH_DB_URL", URL)
    with pytest.raises(SecretConfigError, match="not both"):
        Settings()
    monkeypatch.delenv("GOAL_COACH_DB_URL")
    # ... a password in it is refused at startup, whichever way it arrives
    f.write_text("mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server\n")
    with pytest.raises(DbAuthError, match="must not carry") as e:
        Settings()
    assert "s3cret" not in str(e.value)


def test_a_password_url_stays_file_only_outside_local(monkeypatch):
    monkeypatch.delenv("GOAL_COACH_AUTO_MIGRATE", raising=False)
    monkeypatch.setenv("GOAL_COACH_ENV", "nonprod")  # GOAL_COACH_DB_AUTH is not entra
    monkeypatch.setenv("GOAL_COACH_DB_URL", "mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server")
    with pytest.raises(SecretConfigError, match="refuses") as e:
        Settings()
    assert "s3cret" not in str(e.value)


# -- the token ---------------------------------------------------------------------------------------------------------------


def test_the_token_struct_is_utf16_le_with_a_four_byte_little_endian_length():
    raw = token_struct("aé")
    assert raw == struct.pack("<I", 4) + "aé".encode("utf-16-le") and len(raw) == 8
    assert SQL_COPT_SS_ACCESS_TOKEN == 1256 and SQL_SCOPE == "https://database.windows.net/.default"


def test_entra_connect_puts_a_fresh_token_in_the_connect_arguments_and_drops_trusted_connection():
    credential = FakeCredential()
    cargs, cparams = [CSTR], {}
    entra_connect(credential, cargs, cparams)
    assert credential.scopes == [(SQL_SCOPE,)]
    assert cparams["attrs_before"] == {1256: token_struct(f"{CANARY}.1")}
    assert "Trusted_Connection" not in cargs[0] and "Encrypt=yes" in cargs[0] and "Database=goalcoach" in cargs[0]
    assert "UID" not in cargs[0].upper() and "PWD" not in cargs[0].upper()  # the connection string itself carries no secret


def test_the_engine_fetches_a_token_for_each_new_connection_and_recycles_inside_a_tokens_life():
    credential = FakeCredential()
    engine = db.make_engine(URL, auth="entra", credential=credential)
    assert engine.pool._recycle <= 1800 and engine.pool._pre_ping is True
    seen = []
    for _ in range(3):  # three connections the pool had to open
        cargs, cparams = [CSTR], {}
        engine.dialect.dispatch.do_connect(engine.dialect, None, cargs, cparams)
        seen.append(cparams["attrs_before"][1256])
    assert len(credential.scopes) == 3 and all(s == (SQL_SCOPE,) for s in credential.scopes)
    assert len(set(seen)) == 3  # a new token each time, not one reused
    password_engine = db.make_engine("sqlite://")
    assert not password_engine.dialect.dispatch.do_connect  # no hook in the other modes


def test_the_credential_is_built_only_on_first_use_and_is_the_workload_identitys(monkeypatch):
    built = []
    monkeypatch.setattr("app.db_auth.workload_credential", lambda: built.append(1) or FakeCredential())
    engine = db.make_engine(URL, auth="entra")
    assert built == []  # making an engine contacts nothing
    engine.dialect.dispatch.do_connect(engine.dialect, None, [CSTR], {})
    engine.dialect.dispatch.do_connect(engine.dialect, None, [CSTR], {})
    assert built == [1]  # one credential object for the engine's life; it caches and refreshes its own tokens


def test_the_only_credential_the_app_can_use_for_the_database_is_the_workload_identitys():
    from pathlib import Path

    from app import db_auth

    source = Path(db_auth.__file__).read_text()
    assert "WorkloadIdentityCredential()" in source
    for other in ("DefaultAzureCredential", "ClientSecretCredential", "ManagedIdentityCredential", "AzureCliCredential", "CertificateCredential"):
        assert other not in source.replace("no environment, managed-identity, CLI or client-secret credential", "")


# -- G-12: no token or connection secret reaches a log, an exception message or a traceback ---------------------------------


def test_no_token_reaches_a_log_an_exception_or_a_traceback(caplog):
    caplog.set_level(logging.DEBUG)
    for name in ("sqlalchemy", "sqlalchemy.engine", "sqlalchemy.pool", "azure", "azure.identity", "azure.core"):
        caplog.set_level(logging.DEBUG, logger=name)  # restored at the end of the test, so no other test sees SQL logged at DEBUG
    engine = db.make_engine(URL, auth="entra", credential=FakeCredential())
    engine.dialect.dispatch.do_connect(engine.dialect, None, [CSTR], {})

    class Failing:
        def get_token(self, *scopes, **kwargs):
            raise RuntimeError(f"AADSTS70011 tenant 11111111 client 22222222 {CANARY}")

    with pytest.raises(RuntimeError) as e:
        entra_connect(Failing(), [CSTR], {})
    assert str(e.value) == "could not get an Entra token for the database (RuntimeError)"
    assert CANARY not in "".join(traceback.format_exception(e.value)) and CANARY not in repr(e.value)
    # a real connection attempt that fails (nothing listens on port 1, or no ODBC driver is installed here): the error and the logs stay clean
    pytest.importorskip("pyodbc")
    broken = db.make_engine("mssql+pyodbc://@127.0.0.1:1/db?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes", auth="entra", credential=FakeCredential())
    with pytest.raises(Exception) as err:
        broken.connect()
    text = "".join(traceback.format_exception(err.value)) + caplog.text
    assert CANARY not in text and "attrs_before" not in caplog.text
    assert CANARY not in caplog.text and CANARY not in repr(engine.url) and CANARY not in str(engine.url)


# -- the review round: odbc_connect and every other way a credential could ride in the URL ----------------------------------------


BASE = "mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes"


@pytest.mark.parametrize(
    "query",
    [
        "odbc_connect=DRIVER%3D%7BODBC+Driver+18+for+SQL+Server%7D%3BSERVER%3Dh%3BUID%3Dapp%3BPWD%3Dx",  # the raw ODBC string, with a password
        "ODBC_CONNECT=Server%3Dh%3BPWD%3Dx",
        "odbc_connect=DRIVER%3D%7Bx%7D",  # refused even with nothing secret in it: not parsed, not trusted
        "UID=app", "uid=app", "Uid=app", "PWD=x", "pwd=x", "Pwd=x", "user=app", "password=x", "Password=x",
        "Authentication=ActiveDirectoryPassword", "authentication=SqlPassword", "AUTHENTICATION=x",
        "Trusted_Connection=yes", "access_token=abc", "attrs_before=x", "DSN=mydsn", "FILEDSN=/x", "SAVEFILE=/x",
        "Server=other", "Database=other", "TrustServerCertificate=yes", "Encrypt=no", "Encrypt=optional",
        "sometimes_new_option=1",  # an allow-list: a key nobody thought of is refused too
    ],
)  # fmt: skip
def test_no_query_option_can_carry_a_credential_into_an_entra_url(query):
    with pytest.raises(DbAuthError) as e:
        check_entra_url(make_url(f"{BASE}&{query}"))
    assert "PWD=x" not in str(e.value) and "abc" not in str(e.value)  # the message names the key, never its value


def test_the_odbc_connect_password_case_from_the_review_is_refused():
    url = "mssql+pyodbc:///?odbc_connect=DRIVER%3D%7BODBC+Driver+18+for+SQL+Server%7D%3BSERVER%3Dsql.example.net%3BDATABASE%3Dgoalcoach%3BUID%3Dapp%3BPWD%3Dx"
    with pytest.raises(DbAuthError, match="odbc_connect"):
        check_entra_url(make_url(url))
    with pytest.raises(DbAuthError, match="odbc_connect"):
        db.make_engine(url, auth="entra")


def test_the_options_an_entra_url_may_carry_are_accepted():
    check_entra_url(make_url(f"{BASE}&TrustServerCertificate=no&Connection+Timeout=30&ApplicationIntent=ReadWrite"))


# -- the URL rule: relaxed only in entra mode and only for a URL that passes the entra check ---------------------------------------


def prod_env(monkeypatch, **extra):
    monkeypatch.delenv("GOAL_COACH_AUTO_MIGRATE", raising=False)
    for k in ("GOAL_COACH_DB_URL", "GOAL_COACH_DB_URL_FILE", "GOAL_COACH_DB_AUTH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GOAL_COACH_ENV", "production")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


def test_a_plain_url_setting_is_allowed_only_with_entra_and_only_if_the_entra_check_passes(monkeypatch):
    prod_env(monkeypatch, GOAL_COACH_DB_AUTH="entra", GOAL_COACH_DB_URL=URL)
    assert Settings().db_url == URL  # entra + a URL that passes: a plain setting is fine, even in production
    for bad in (
        "mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server",
        "mssql+pyodbc:///?odbc_connect=DRIVER%3D%7Bx%7D%3BUID%3Dapp%3BPWD%3Dx",
        "mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server&PWD=x",
    ):
        monkeypatch.setenv("GOAL_COACH_DB_URL", bad)
        with pytest.raises(DbAuthError) as e:
            Settings()  # not accepted as a plain setting: refused, and the secret is not echoed
        assert "s3cret" not in str(e.value) and "PWD=x" not in str(e.value)


def test_a_plain_url_setting_is_not_relaxed_without_entra(monkeypatch):
    prod_env(monkeypatch, GOAL_COACH_DB_URL=URL)  # a perfectly secret-free URL, but the mode is password
    with pytest.raises(SecretConfigError, match="refuses"):
        Settings()
    monkeypatch.setenv("GOAL_COACH_DB_AUTH", "password")
    with pytest.raises(SecretConfigError, match="refuses"):
        Settings()


def test_password_mode_outside_local_still_requires_the_file(monkeypatch, tmp_path):
    f = tmp_path / "db-url"
    f.write_text("mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server\n")
    prod_env(monkeypatch, GOAL_COACH_DB_URL_FILE=str(f))
    assert "s3cret" in Settings().db_url  # the file form works
    monkeypatch.delenv("GOAL_COACH_DB_URL_FILE")
    monkeypatch.setenv("GOAL_COACH_DB_URL", "mssql+pyodbc://app:s3cret@h:1433/db?driver=ODBC+Driver+18+for+SQL+Server")
    with pytest.raises(SecretConfigError, match="refuses"):
        Settings()  # the plain form does not
    monkeypatch.setenv("GOAL_COACH_ENV", "local")
    assert "s3cret" in Settings().db_url  # local allows it


# -- the credential caches tokens ---------------------------------------------------------------------------------------------------


def test_the_workload_identity_credential_caches_tokens_so_many_connections_make_one_token_call(tmp_path):
    """The real azure-identity WorkloadIdentityCredential (not a fake) against a stand-in token endpoint that counts requests."""
    import json

    import requests
    from azure.core.pipeline.transport import RequestsTransport
    from azure.identity import WorkloadIdentityCredential

    token_calls: list[str] = []

    class Raw:  # what azure-core expects of a response's urllib3 body
        enforce_content_length = False

        def __init__(self, data: bytes) -> None:
            import io

            self._b = io.BytesIO(data)

        def read(self, *a, **k):
            return self._b.read(*a)

        def close(self):
            pass

        def release_conn(self):
            pass

    class Endpoint(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            response = requests.Response()
            response.status_code, response.request, response.url = 200, request, request.url
            if "openid-configuration" in request.url:
                body = {"token_endpoint": "https://login.example.test/tenant/oauth2/v2.0/token", "authorization_endpoint": "https://login.example.test/a", "issuer": "https://login.example.test/tenant/v2.0"}
            else:
                token_calls.append(request.url)
                body = {"access_token": f"{CANARY}.{len(token_calls)}", "expires_in": 3600, "token_type": "Bearer"}
            response._content = json.dumps(body).encode()
            response.raw = Raw(response._content)
            response.headers["Content-Type"] = "application/json"
            return response

        def close(self):
            pass

    session = requests.Session()
    session.mount("https://", Endpoint())
    assertion = tmp_path / "federated-token"
    assertion.write_text("a.b.c")
    credential = WorkloadIdentityCredential(
        tenant_id="tenant", client_id="client", token_file_path=str(assertion), authority="login.example.test",
        transport=RequestsTransport(session=session), disable_instance_discovery=True,
    )  # fmt: skip
    engine = db.make_engine(URL, auth="entra", credential=credential)
    tokens = []
    for _ in range(5):  # five new connections
        cparams: dict = {}
        engine.dialect.dispatch.do_connect(engine.dialect, None, [CSTR], cparams)
        tokens.append(cparams["attrs_before"][1256])
    assert len(token_calls) == 1, "the credential must cache: one token request for five connections"
    assert len(set(tokens)) == 1


# -- round 3: case-split duplicates, the pinned driver, and the final string the driver will see ------------------------------------------------


D18 = "driver=ODBC+Driver+18+for+SQL+Server"
CASE_SPLIT = [
    f"mssql+pyodbc://@h:1433/db?{D18}&encrypt=no&Encrypt=yes",
    f"mssql+pyodbc://@h:1433/db?{D18}&Encrypt=yes&trustservercertificate=yes&TrustServerCertificate=no",
]


@pytest.mark.parametrize("url", CASE_SPLIT)
def test_an_option_given_twice_in_different_case_is_refused_at_the_url_layer(url):
    with pytest.raises(DbAuthError, match="more than once"):
        check_entra_url(make_url(url))
    with pytest.raises(DbAuthError, match="more than once"):
        db.make_engine(url, auth="entra")


def test_the_same_option_repeated_in_the_same_case_and_a_padded_key_are_refused_too():
    for url in (f"mssql+pyodbc://@h:1433/db?{D18}&Encrypt=no&Encrypt=yes", f"mssql+pyodbc://@h:1433/db?{D18}&Encrypt=yes&%20encrypt=no", f"mssql+pyodbc://@h:1433/db?{D18}&{D18}"):
        with pytest.raises(DbAuthError, match="more than once"):
            check_entra_url(make_url(url))


@pytest.mark.parametrize("url", CASE_SPLIT)
def test_the_dialect_really_hands_the_driver_both_so_the_final_string_check_is_what_makes_this_safe(url):
    """The review's two URLs, through the real pyodbc dialect with NO URL check (password mode): the connection string the driver would get has
    the first value first, which is the one ODBC acts on. The second layer refuses it independently of the URL layer."""
    engine = db.make_engine(url, auth="password")
    cargs, _ = engine.dialect.create_connect_args(make_url(url))
    assert ("encrypt=no;Encrypt=yes" in cargs[0]) or ("trustservercertificate=yes;TrustServerCertificate=no" in cargs[0])
    with pytest.raises(DbAuthError, match="more than once"):
        entra_connect(FakeCredential(), list(cargs), {})


def test_driver_17_driver_missing_and_other_drivers_are_refused():
    for url in (
        "mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+17+for+SQL+Server",
        "mssql+pyodbc://@h:1433/db?driver=ODBC+Driver+17+for+SQL+Server&Encrypt=yes",
        "mssql+pyodbc://@h:1433/db?Encrypt=yes",  # no driver: SQLAlchemy would pick its default
        "mssql+pyodbc://@h:1433/db?driver=SQL+Server",
        "mssql+pyodbc://@h:1433/db?driver=odbc+driver+18+for+sql+server",
    ):
        with pytest.raises(DbAuthError, match="needs driver=ODBC\\+Driver\\+18"):
            check_entra_url(make_url(url))
    check_entra_url(make_url(f"mssql+pyodbc://@h:1433/db?{D18}"))  # no Encrypt given: Driver 18 encrypts by default, which is why the driver is pinned


@pytest.mark.parametrize(
    ("cstr", "match"),
    [
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Database=d;encrypt=no;Encrypt=yes;", "more than once"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Encrypt=yes;trustservercertificate=yes;TrustServerCertificate=no", "more than once"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;UID=app;PWD=x", "pwd, uid"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;pwd=x", "pwd"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Authentication=ActiveDirectoryPassword", "authentication"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;AUTHENTICATION = SqlPassword", "authentication"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;DSN=x", "dsn"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Encrypt=no", "Encrypt=yes"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Encrypt=Optional", "Encrypt=yes"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;Encrypt=false", "Encrypt=yes"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;TrustServerCertificate=Yes", "TrustServerCertificate=no"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;TrustServerCertificate=true", "TrustServerCertificate=no"),
        ("DRIVER={ODBC Driver 17 for SQL Server};Server=h;Encrypt=yes", "DRIVER="),
        ("Server=h;Encrypt=yes", "DRIVER="),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server={h;Database=d", "unterminated"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server={h}x;Database=d", "after a closing"),
        ("DRIVER={ODBC Driver 18 for SQL Server};Server=h;oops;Database=d", "without '='"),
    ],
)  # fmt: skip
def test_a_crafted_final_connection_string_is_refused_whatever_the_dialect_did(cstr, match):
    credential = FakeCredential()
    with pytest.raises(DbAuthError, match=match) as e:
        entra_connect(credential, [cstr], {})
    assert credential.scopes == [], "no token is requested for a connection string that is refused"
    assert "app" not in str(e.value) and "=x" not in str(e.value)  # names the key, never a value


def test_braces_are_honoured_so_a_semicolon_or_a_credential_lookalike_inside_a_value_is_not_a_key():
    ok = "DRIVER={ODBC Driver 18 for SQL Server};Server={tcp:h,1433};Database={my;UID=db};Application Name={a}}b;PWD=c};Encrypt=yes;Trusted_Connection=Yes;"
    credential, cparams = FakeCredential(), {}
    cargs = [ok]
    entra_connect(credential, cargs, cparams)
    assert "Trusted_Connection" not in cargs[0] and "Database={my;UID=db}" in cargs[0] and "Application Name={a}}b;PWD=c}" in cargs[0]
    assert parse_odbc(cargs[0])[3] == ("Application Name", "a}b;PWD=c", "Application Name={a}}b;PWD=c};")
    assert credential.scopes == [(SQL_SCOPE,)] and 1256 in cparams["attrs_before"]
    # and a REAL top-level credential after braces is still caught
    with pytest.raises(DbAuthError, match="uid"):
        entra_connect(FakeCredential(), ["DRIVER={ODBC Driver 18 for SQL Server};Server={a;b};UID=app"], {})


def test_trusted_connection_inside_a_braced_value_is_left_alone_and_a_real_one_is_removed():
    cargs = ["DRIVER={ODBC Driver 18 for SQL Server};Server=h;Application Name={Trusted_Connection=Yes};trusted_connection=YES;Encrypt=yes"]
    entra_connect(FakeCredential(), cargs, {})
    assert "Application Name={Trusted_Connection=Yes}" in cargs[0] and cargs[0].lower().count("trusted_connection") == 1
    assert parse_odbc("A=1;B={x;y};C=3") == [("A", "1", "A=1;"), ("B", "x;y", "B={x;y};"), ("C", "3", "C=3")]


def test_the_connection_string_the_real_dialect_builds_for_a_good_url_passes_the_final_check():
    url = make_url(URL)
    engine = db.make_engine(URL, auth="password")
    cargs, _ = engine.dialect.create_connect_args(url)
    cargs, cparams = list(cargs), {}
    entra_connect(FakeCredential(), cargs, cparams)
    assert "Trusted_Connection" not in cargs[0] and "Encrypt=yes" in cargs[0] and 1256 in cparams["attrs_before"]
