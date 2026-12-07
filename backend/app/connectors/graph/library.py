"""The job-description library reader: lists the .docx files of one SharePoint document library and downloads them.

Job side only (LLD-04): it uses the same GraphClient as the team-goals connector (app-only, certificate assertion,
Retry-After honoured on 429/503 by `GraphClient._send`) and is imported only by `app.jobs`. The web process never
imports it (tests/test_role_context_credentials.py).

    GET /sites/{host}:{path}                          -> site id (skipped when a site id is configured)
    GET /sites/{site}/drives                          -> pick the library by name
    GET /drives/{drive}/root/children                 -> the files (or .../root:/{folder}:/children), paged:
                                                         follow @odata.nextLink, same Graph origin only
    GET /drives/{drive}/items/{id}/content            -> 302 to a pre-authenticated URL (no auth header on it)

Never logs or raises with names, file content or tokens: errors carry the vendor's error code only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from ...connectors.errors import ConnectorConfigError, ConnectorError, Unavailable
from .client import NAME, GraphClient

DOCX = ".docx"
SELECT = "id,name,eTag,lastModifiedDateTime,size,file,folder"
MAX_PAGES = 500


@dataclass(frozen=True)
class LibraryItem:
    id: str
    name: str
    etag: str
    modified: str | None
    size: int | None
    mime: str | None


@dataclass
class Listing:
    items: list[LibraryItem] = field(default_factory=list)
    # What was left out, by category: folder, not_docx, lock_file, other, malformed. Counts only.
    skipped: dict[str, int] = field(default_factory=dict)
    pages: int = 0


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlsplit(url)
    return (p.scheme.lower(), (p.hostname or "").lower(), p.port)


class JdLibrary:
    def __init__(self, client: GraphClient, *, library_name: str, site_id: str | None = None, site_host: str | None = None, site_path: str | None = None, folder: str | None = None) -> None:
        self.client = client
        self.library_name = library_name
        self.folder = (folder or "").strip("/") or None
        self._site_id = site_id
        self._site_host = site_host
        self._site_path = site_path
        self._drive_id: str | None = None

    # -- resolution -----------------------------------------------------------------------------------------------
    def site_id(self) -> str:
        if self._site_id:
            return self._site_id
        if not (self._site_host and self._site_path):
            raise ConnectorConfigError("The job-description library needs JD_SITE_ID, or JD_SITE_HOST and JD_SITE_PATH.")
        self._site_id = self.client.site_id(self._site_host, self._site_path)
        return self._site_id

    def drive_id(self) -> str:
        if self._drive_id:
            return self._drive_id
        found: list[str] = []
        for drive in self._pages(f"/sites/{self.site_id()}/drives")[0]:
            if library_name_of(drive) == self.library_name and drive.get("id"):
                found.append(str(drive["id"]))
        if not found:
            raise ConnectorConfigError("No document library named by JD_LIBRARY_NAME was found on the site.")
        if len(found) > 1:
            raise ConnectorConfigError("More than one document library matches JD_LIBRARY_NAME.")
        self._drive_id = found[0]
        return self._drive_id

    # -- listing --------------------------------------------------------------------------------------------------
    def _pages(self, first: str) -> tuple[list[dict], int]:
        """Every entry of a paged collection, and the page count. A nextLink off the Graph origin is refused, never followed."""
        origin = _origin(str(self.client.http.base_url))
        url, seen, entries = first, set(), []
        for page in range(1, MAX_PAGES + 1):
            body = self.client.get_json(url)
            entries += [e for e in body.get("value") or [] if isinstance(e, dict)]
            nxt = body.get("@odata.nextLink")
            if not nxt:
                return entries, page
            if not isinstance(nxt, str) or _origin(nxt) != origin or nxt in seen:
                raise ConnectorError(NAME, None, "bad-next-link", "a paging link was refused")
            seen.add(nxt)
            url = nxt
        raise Unavailable(NAME, None, "too-many-pages", "the listing did not end")

    def list_docx(self) -> Listing:
        drive = self.drive_id()
        root = f"/drives/{drive}/root:/{quote(self.folder)}:/children" if self.folder else f"/drives/{drive}/root/children"
        entries, pages = self._pages(f"{root}?$select={SELECT}&$top=200")
        out = Listing(pages=pages)
        for entry in entries:
            item, category = _classify(entry)
            if item is not None:
                out.items.append(item)
            else:
                out.skipped[category] = out.skipped.get(category, 0) + 1
        return out

    # -- download -------------------------------------------------------------------------------------------------
    def download(self, item: LibraryItem) -> bytes:
        data = self.client.drive_content(self.drive_id(), item.id)
        if data is None:  # only a conditional request gets a 304; we send none
            raise Unavailable(NAME, 304, "not-modified", "the file was not returned")
        return data


def library_name_of(drive: dict) -> str:
    return str(drive.get("name") or drive.get("displayName") or "")


def _classify(entry: dict) -> tuple[LibraryItem | None, str]:
    if "folder" in entry:
        return None, "folder"
    if "file" not in entry:
        return None, "other"
    name, item_id, etag = entry.get("name"), entry.get("id"), entry.get("eTag")
    if not (isinstance(name, str) and name and isinstance(item_id, str) and item_id and isinstance(etag, str) and etag):
        return None, "malformed"
    if not name.lower().endswith(DOCX):
        return None, "not_docx"
    if name.startswith("~$"):  # Word's lock file for a document someone has open
        return None, "lock_file"
    mime = (entry.get("file") or {}).get("mimeType")
    size = entry.get("size")
    modified = entry.get("lastModifiedDateTime")
    return LibraryItem(item_id, name, etag, modified if isinstance(modified, str) else None, size if isinstance(size, int) else None, mime if isinstance(mime, str) else None), ""
