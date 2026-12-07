"""The job-description library reader against the fake document library: paging, Retry-After, skipping, nextLink
vetting, auth failures, download. Offline."""

from __future__ import annotations

import httpx
import pytest

from app.connectors.errors import ConnectorConfigError, ConnectorError, RateLimited, Unavailable
from app.connectors.graph.fake_library import DOCX_MIME, FakeLibrary
from app.connectors.graph.library import JdLibrary, LibraryItem
from app.jobs.jd_config import load
from app.jobs.refresh_content import build_library


class Rec(httpx.BaseTransport):
    """Records (host, path, had Authorization) of every request; exposes the fake as `handler`."""

    def __init__(self, inner: httpx.MockTransport) -> None:
        self.inner, self.handler, self.seen = inner, inner.handler, []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.host, request.url.path, "Authorization" in request.headers))
        return self.inner.handle_request(request)


def make(lib: FakeLibrary, **cfg_overrides):
    cfg = load({}, force_mock=True)
    sleeps: list[float] = []
    box: list[Rec] = []

    def wrap(t, _name):
        box.append(Rec(t))
        return box[0]

    library, http = build_library(cfg, fake_library=lib, wrap=wrap, sleeper=sleeps.append)
    return library, box[0], sleeps


def docs(n: int) -> list[tuple[str, bytes]]:
    return [(f"Role {i:02d}.docx", f"bytes {i}".encode()) for i in range(n)]


def test_lists_every_page_and_counts_what_it_skips():
    lib = FakeLibrary(docs(10), page_size=3)
    library, rec, _ = make(lib)
    listing = library.list_docx()
    assert [i.name for i in listing.items] == [f"Role {i:02d}.docx" for i in range(10)]
    assert listing.pages >= 4  # 12 entries in pages of 3
    assert listing.skipped == {"folder": 1, "not_docx": 1}
    assert lib.count("children") == listing.pages
    item = listing.items[0]
    assert item.etag and item.modified and item.size == len(b"bytes 0") and item.mime == DOCX_MIME


def test_skips_non_docx_lock_files_and_odd_entries_but_accepts_any_case():
    lib = FakeLibrary([("A.docx", b"a"), ("B.DOCX", b"b"), ("~$A.docx", b"x"), ("notes.txt", b"t"), ("legacy.doc", b"d"), ("macro.docm", b"m")], page_size=2)
    listing = make(lib)[0].list_docx()
    assert sorted(i.name for i in listing.items) == ["A.docx", "B.DOCX"]
    assert listing.skipped == {"lock_file": 1, "not_docx": 4, "folder": 1}  # notes, legacy, macro, and extras' pdf


def test_a_folder_setting_lists_that_folder_only():
    lib = FakeLibrary(docs(5), folder="Active JDs", page_size=2)
    library, _, _ = make(lib)
    library.folder = "Active JDs"
    assert len(library.list_docx().items) == 5
    library.folder = None  # the library root only holds the folder
    listing = library.list_docx()
    assert listing.items == [] and listing.skipped == {"folder": 1}


def test_retry_after_is_honoured_on_429_and_503():
    lib = FakeLibrary(docs(2))
    library, rec, sleeps = make(lib)
    err = {"error": {"code": "activityLimitReached", "message": "x"}}
    rec.handler.inject("/children", httpx.Response(429, json=err, headers={"Retry-After": "7"}))
    rec.handler.inject("/drives", httpx.Response(503, json=err, headers={"Retry-After": "3"}))
    assert len(library.list_docx().items) == 2
    assert sleeps == [3.0, 7.0]  # the drive lookup is first, then the listing


def test_a_throttle_that_never_clears_raises_rate_limited_with_the_wait():
    lib = FakeLibrary(docs(2))
    library, rec, sleeps = make(lib)
    rec.handler.inject("/children", httpx.Response(429, json={"error": {"code": "tooManyRequests"}}, headers={"Retry-After": "11"}), times=5)
    with pytest.raises(RateLimited) as e:
        library.list_docx()
    assert e.value.retry_after == 11.0 and sleeps == [11.0, 11.0]


def test_a_next_link_off_the_graph_origin_is_refused_and_never_requested():
    lib = FakeLibrary(docs(9), page_size=3)
    lib.next_link_origin = "https://evil.mock.invalid"
    library, rec, _ = make(lib)
    with pytest.raises(ConnectorError) as e:
        library.list_docx()
    assert e.value.code == "bad-next-link"
    assert all(host != "evil.mock.invalid" for host, _, _ in rec.seen)


@pytest.mark.parametrize("status,code", [(401, "InvalidAuthenticationToken"), (403, "accessDenied")])
def test_auth_failures_are_not_retried_and_leak_nothing(status, code):
    lib = FakeLibrary(docs(2))
    library, rec, sleeps = make(lib)
    rec.handler.inject("/children", httpx.Response(status, json={"error": {"code": code, "message": "secret detail"}}))
    with pytest.raises(Unavailable) as e:
        library.list_docx()
    assert e.value.http_status == status and e.value.code == code
    assert "secret detail" not in str(e.value) and "mock-graph-" not in str(e.value)
    assert sleeps == [] and sum(1 for _, p, _a in rec.seen if p.endswith("/children")) == 1


def test_an_unknown_library_name_is_a_config_error():
    library, _, _ = make(FakeLibrary(docs(1)))
    library.library_name = "Nope"
    with pytest.raises(ConnectorConfigError) as e:
        library.list_docx()
    assert "JD_LIBRARY_NAME" in str(e.value) and "Nope" not in str(e.value)


def test_a_configured_site_id_skips_the_site_lookup():
    from app.connectors.graph.fake_library import MOCK_SITE_ID

    library, rec, _ = make(FakeLibrary(docs(1)))
    library._site_id = MOCK_SITE_ID
    library.list_docx()
    assert not any(":/sites" in p for _, p, _a in rec.seen)


def test_download_follows_the_302_without_an_auth_header_and_a_matching_etag_gives_304():
    data = [("A.docx", b"alpha bytes"), ("B.docx", b"beta bytes")]
    lib = FakeLibrary(data)
    library, rec, _ = make(lib)
    items = {i.name: i for i in library.list_docx().items}
    assert library.download(items["B.docx"]) == b"beta bytes"
    host_calls = [(h, a) for h, p, a in rec.seen if h == "download.mock.invalid"]
    assert host_calls == [("download.mock.invalid", False)]
    assert library.client.drive_content(library.drive_id(), items["A.docx"].id, if_none_match=items["A.docx"].etag) is None
    assert lib.count("download") == 1  # the 304 downloaded nothing


def test_a_download_link_works_once():
    lib = FakeLibrary([("A.docx", b"x")])
    library, rec, _ = make(lib)
    item = library.list_docx().items[0]
    r = library.client.http.get("/drives/b!mock-jd-drive/items/" + item.id + "/content", headers={"Authorization": f"Bearer {library.client.token()}"})
    link = r.headers["Location"]
    assert library.client.http.get(link).status_code == 200
    assert library.client.http.get(link).status_code == 401


def test_a_missing_file_is_a_clean_error():
    library, _, _ = make(FakeLibrary(docs(1)))
    with pytest.raises(Unavailable) as e:
        library.download(LibraryItem("01NOPE", "x.docx", "e", None, None, None))
    assert e.value.http_status == 404
