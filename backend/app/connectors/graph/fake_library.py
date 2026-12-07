"""An in-process fake SharePoint document library for the job-description reader. Used through FakeGraph (fake.py).

Serves: the site, its drives (the library plus a decoy), the library's children WITH paging (`@odata.nextLink`, several
pages), per-item eTags, and /content as a 302 to the download host (or 304 for a matching If-None-Match). Items are an
injected list of (file name, bytes); the default is the synthetic JD fixtures (rolecontext/jd_fixtures.py), built in
memory, plus a folder and a non-.docx file so the reader's skipping is exercised. Tests change the library with `add`,
`replace`, `touch` and `remove`, and read `log` to count requests. Invented data only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

MOCK_SITE_HOST = "example.sharepoint.com"
MOCK_SITE_PATH = "/sites/mock-careers"
MOCK_SITE_ID = "example.sharepoint.com,00000000-0000-4000-8000-0000000000c1,00000000-0000-4000-8000-0000000000c2"
MOCK_LIBRARY = "Job Descriptions"
MOCK_FOLDER = None
MOCK_DRIVE_ID = "b!mock-jd-drive"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOWNLOAD_HOST = "download.mock.invalid"
MODIFIED = "2026-11-01T09:00:00Z"


def _err(status: int, code: str, message: str) -> httpx.Response:
    inner = {"request-id": "00000000-0000-4000-8000-0000000000bb", "date": "2026-11-12T10:00:00"}
    return httpx.Response(status, json={"error": {"code": code, "message": message, "innerError": inner}})


@dataclass
class _Entry:
    id: str
    name: str
    data: bytes | None  # None for a folder
    version: int = 1
    modified: str = MODIFIED

    @property
    def etag(self) -> str:
        return f'"{{MOCK-{self.id}}},{self.version}"'

    def json(self) -> dict:
        body = {"id": self.id, "name": self.name, "eTag": self.etag, "lastModifiedDateTime": self.modified, "size": len(self.data or b"")}
        if self.data is None:
            body["folder"] = {"childCount": 0}
        else:
            body["file"] = {"mimeType": DOCX_MIME if self.name.lower().endswith(".docx") else "application/octet-stream"}
        return body


def default_items() -> list[tuple[str, bytes]]:
    from ...rolecontext.jd_fixtures import JD_FIXTURES

    return [(f.filename, f.data) for f in JD_FIXTURES]


@dataclass
class FakeLibrary:
    items: Iterable[tuple[str, bytes]] | None = None
    folder: str | None = MOCK_FOLDER  # when set, the files live in this folder, not at the library root
    page_size: int = 4
    extras: bool = True  # a folder and a .pdf among the files
    site_host: str = MOCK_SITE_HOST
    site_path: str = MOCK_SITE_PATH
    library_name: str = MOCK_LIBRARY
    next_link_origin: str | None = None  # tests: make nextLink point somewhere else (it must be refused)
    log: list[tuple[str, str]] = field(default_factory=list)  # (kind, item id or ""): children | content | download
    _entries: dict[str, _Entry] = field(default_factory=dict)
    _downloads: dict[str, bytes] = field(default_factory=dict)
    _n: int = 0

    def __post_init__(self) -> None:
        for name, data in default_items() if self.items is None else self.items:
            self.add(name, data)
        if self.extras:
            self._new("Archive", None)
            self._new("Org chart.pdf", b"%PDF-1.4 fake")

    # -- mutation (tests) -----------------------------------------------------------------------------------------
    def _new(self, name: str, data: bytes | None) -> _Entry:
        self._n += 1
        entry = _Entry(f"01MOCKJD{self._n:05d}", name, data)
        self._entries[name] = entry
        return entry

    def add(self, name: str, data: bytes) -> str:
        return self._new(name, data).id

    def replace(self, name: str, data: bytes) -> None:
        e = self._entries[name]
        e.data, e.version = data, e.version + 1

    def touch(self, name: str) -> None:
        """A new eTag with the same bytes (someone saved the file again)."""
        self._entries[name].version += 1

    def remove(self, name: str) -> None:
        del self._entries[name]

    def item_id(self, name: str) -> str:
        return self._entries[name].id

    def count(self, kind: str) -> int:
        return sum(1 for k, _ in self.log if k == kind)

    # -- the endpoints --------------------------------------------------------------------------------------------
    def _children(self) -> list[_Entry]:
        return list(self._entries.values())

    def handle(self, rel: str, request: httpx.Request, graph_origin: str) -> httpx.Response | None:
        drive = MOCK_DRIVE_ID
        if rel == f"/sites/{self.site_host}:{self.site_path}":
            return httpx.Response(200, json={"id": MOCK_SITE_ID, "name": "mock-careers", "webUrl": f"https://{self.site_host}{self.site_path}"})
        if rel == f"/sites/{MOCK_SITE_ID}/drives":
            return httpx.Response(200, json={"value": [
                {"id": "b!mock-assets", "name": "Site Assets", "driveType": "documentLibrary"},
                {"id": drive, "name": self.library_name, "driveType": "documentLibrary"},
            ]})
        root_children = f"/drives/{drive}/root/children"
        folder_children = f"/drives/{drive}/root:/{self.folder}:/children" if self.folder else None
        if rel == root_children or rel == folder_children:
            files = self._children()
            if self.folder and rel == root_children:
                files = [_Entry("01MOCKFOLDER", self.folder, None)]
            return self._page(request, files, graph_origin)
        if rel.startswith(f"/drives/{drive}/items/") and rel.endswith("/content"):
            return self._content(request, rel.split("/")[4])
        return None

    def _page(self, request: httpx.Request, files: list[_Entry], graph_origin: str) -> httpx.Response:
        self.log.append(("children", ""))
        start = int(request.url.params.get("$skiptoken", "0") or 0)
        chunk = files[start : start + self.page_size]
        body: dict = {"value": [e.json() for e in chunk]}
        if start + self.page_size < len(files):
            origin = self.next_link_origin or graph_origin
            body["@odata.nextLink"] = f"{origin}{request.url.path}?{urlencode({'$skiptoken': start + self.page_size})}"
        return httpx.Response(200, json=body)

    def _content(self, request: httpx.Request, item_id: str) -> httpx.Response:
        entry = next((e for e in self._entries.values() if e.id == item_id and e.data is not None), None)
        if entry is None:
            return _err(404, "itemNotFound", "The resource could not be found.")
        self.log.append(("content", item_id))
        if request.headers.get("If-None-Match") == entry.etag:
            return httpx.Response(304)
        token = uuid.uuid4().hex
        self._downloads[token] = entry.data or b""
        return httpx.Response(302, headers={"Location": f"https://{DOWNLOAD_HOST}/download/{token}"})

    def take_download(self, token: str) -> bytes | None:
        data = self._downloads.pop(token, None)
        if data is not None:
            self.log.append(("download", ""))
        return data
