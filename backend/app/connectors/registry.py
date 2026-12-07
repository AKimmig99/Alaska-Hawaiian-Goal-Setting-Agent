"""The connectors the web app uses, built once at startup from configuration.

- SuccessFactors is called per request, as the signed-in person (see successfactors/web.py).
- Smartsheet and Graph are job-called: the refresh job (app.connectors.refresh) reads them and
  writes snapshots; the web app only reads the snapshots. In mock mode, startup runs the mock
  refresh once if a snapshot is missing, so the demo has grounding data without a job.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import httpx
from sqlalchemy.engine import Engine

from . import config as cfgmod
from .config import SfConfig
from .snapshot import SnapshotStore, is_stale
from .successfactors.web import SuccessFactorsAccess

Wrap = Callable[[httpx.BaseTransport, str], httpx.BaseTransport]
SNAPSHOT_NAMES = ("smartsheet", "graph")

SOURCE_LABELS = {
    "successfactors": ("SuccessFactors", "goals and reporting chain"),
    "smartsheet": ("Smartsheet", "enterprise goals"),
    "graph": ("SharePoint Excel (Microsoft Graph)", "team and division goals"),
}


@dataclass
class Connectors:
    """What the web process holds: SuccessFactors' configuration (it reads SF as the signed-in
    person) and the snapshot folder. It never loads the Smartsheet or Graph credentials; it reads
    only their `_MODE`, to know which snapshots to trust (CON18)."""

    sf_config: SfConfig
    sf: SuccessFactorsAccess
    snapshots: SnapshotStore
    max_age_days: int
    modes: dict[str, str]
    env: Mapping[str, str] | None = None

    @classmethod
    def from_env(cls, *, current_year: int, env: Mapping[str, str] | None = None, wrap: Wrap | None = None, engine: Engine | None = None) -> Connectors:
        env_ = os.environ if env is None else env
        sf = cfgmod.load_sf(env_)
        max_age = cfgmod.snapshot_max_age_days(env_)
        modes = {name: cfgmod.mode_of(env_, name.upper()) for name in SNAPSHOT_NAMES}
        return cls(sf, SuccessFactorsAccess(sf, current_year=current_year, wrap=wrap, engine=engine), SnapshotStore(engine), max_age, modes, env)

    def ensure_mock_snapshots(self) -> None:
        """Mock mode only: write the Smartsheet and Graph snapshots from their fakes when missing
        (or left over from the other mode). Live snapshots are written by the job, never here."""
        from .refresh import refresh

        for name in SNAPSHOT_NAMES:
            if self.modes[name] == cfgmod.MOCK and self.snapshot(name) is None:
                refresh(cfgmod.mock_refresh(self.env), self.snapshots, [name])

    def snapshot(self, name: str) -> dict | None:
        """The snapshot, or None when missing or written in a different mode than configured: a mock
        snapshot is never shown as live data, nor a live one in a mock demo."""
        snap = self.snapshots.read(name)
        if snap is None or snap.get("mode") != self.modes[name]:
            return None
        return snap

    def status(self) -> list[dict]:
        """Per connector: mode, a plain label, when it was last refreshed. Never hosts, ids or tokens.
        For snapshot sources the mode is the snapshot's own, the same field the grounding chips use."""
        out = []
        for name, (source, what) in SOURCE_LABELS.items():
            if name == "successfactors":
                mode = self.sf_config.mode
                extra: dict = {"lastRefreshed": None, "sourceModified": None, "stale": False, "read": "per request"}
            else:
                snap = self.snapshot(name)
                mode = snap["mode"] if snap else self.modes[name]
                refreshed = snap.get("refreshedAt") if snap else None
                extra = {
                    "lastRefreshed": refreshed,
                    "sourceModified": ((snap or {}).get("provenance") or {}).get("sourceModifiedAt"),
                    "stale": is_stale(refreshed, self.max_age_days) if snap else True,
                    "read": "snapshot",
                }
            label = f"{source} · {mode}" + (" · source unconfirmed" if name == "graph" else "")
            out.append({"id": name, "source": source, "what": what, "mode": mode, "label": label, **extra})
        return out

    def close(self) -> None:
        self.sf.close()
