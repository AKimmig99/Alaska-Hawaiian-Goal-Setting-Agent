"""Who may sign in: the pilot allow-list.

**A mounted file, not git and not personas.yaml.** `GOAL_COACH_PILOT_FILE` is the path of a file with one PeopleSoft /
SuccessFactors user id per line (`#` starts a comment). It is mounted like any other secret (Key Vault CSI or a Kubernetes
Secret) and read through `secret_files.read_secret`, so the same rules apply: both `GOAL_COACH_PILOT` and `GOAL_COACH_PILOT_FILE`
set is refused, and the bare `GOAL_COACH_PILOT` (the ids as text) works in local only, with a warning in demo and refused in nonprod
and production. So real employee ids never enter a git-tracked file, and Alaska can change the list by updating the mount, with no
deploy: the file is re-read when it changes (mtime or size). A file that can't be read or holds a malformed id fails startup;
a bad *reload* keeps the last good list and logs the error class (never an id). Chosen over a database table because the list
is Alaska-owned data that would otherwise need a write path, an admin tool and its own audit trail, and because a mounted
file is how every other Alaska-supplied value reaches this app.

`personas.yaml` is for synthetic people and counts only in the local and demo environments (`SignInConfig.synthetic_ok`).
In any other environment a persona id can sign in only if the pilot file lists it, and then gets the generic profile below,
never the persona's synthetic data.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path

from .coach.personas import DEFAULT_PERSONA_ID, Manager, Persona, get_persona
from .secret_files import SecretConfigError, read_secret
from .signin import SignInConfig

log = logging.getLogger("goal_coach.pilot")
USER_ID = re.compile(r"^[A-Za-z0-9._@-]{1,100}$")  # the SuccessFactors user id shape (connectors/successfactors/odata.py)


class PilotFileError(RuntimeError):
    """The pilot file can't be read or holds something that isn't a user id. Never carries an id."""


def _parse(source: dict[str, str]) -> frozenset[str]:
    try:
        text = read_secret(source, "GOAL_COACH_PILOT")
    except SecretConfigError as e:
        raise PilotFileError(str(e)) from None
    if text is None:
        raise PilotFileError("GOAL_COACH_PILOT_FILE can't be read.")
    ids = [part.strip() for line in text.splitlines() for part in line.split("#", 1)[0].split(",")]
    ids = [i for i in ids if i]
    if any(not USER_ID.match(i) for i in ids):
        raise PilotFileError("GOAL_COACH_PILOT_FILE has a line that isn't a user id (one id per line, # for comments).")
    return frozenset(ids)


class PilotList:
    def __init__(self, source: dict[str, str]) -> None:
        self.source = source
        self.path = Path(source["GOAL_COACH_PILOT_FILE"]) if source.get("GOAL_COACH_PILOT_FILE") else None
        self._ids = _parse(source)  # startup: a bad file stops the app
        self._stamp = self._stat()

    def _stat(self) -> tuple[int, int] | None:
        if self.path is None:
            return None  # the bare env form: fixed for the life of the process
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def contains(self, user_id: str) -> bool:
        stamp = self._stat()
        if stamp != self._stamp:
            try:
                self._ids = _parse(self.source)
                self._stamp = stamp
            except PilotFileError as e:
                log.error("pilot list reload failed, keeping the last good list: %s", e)
                self._stamp = stamp  # don't retry (and log) on every request until it changes again
        return user_id in self._ids


def pilot_persona(user_id: str, name: str | None) -> Persona:
    """The generic profile of a pilot person who has no persona record. Their role family, career stage and manager
    come from SuccessFactors once that is wired into the profile (not yet: an Alaska decision); until then the coach
    uses the default family's questions and says nothing about a manager or a step."""
    base = get_persona(DEFAULT_PERSONA_ID)
    assert base is not None
    first = (name or "").strip().split(" ")[0][:40] or "there"
    initials = "".join(w[0] for w in (name or "").split()[:2]).upper() or "?"
    return replace(
        base, id=user_id, first_name=first, last_name=(name or "").strip()[len(first):].strip()[:60], initials=initials,
        role_title="", career_step="", division="", team="", base="", manager=Manager("your", "manager", ""),
        illustrative_note=None,
    )  # fmt: skip


def resolve_person(cfg: SignInConfig, pilot: PilotList | None, user_id: str, name: str | None) -> Persona | None:
    """The Persona for a signed-in user id, or None when they may not use the app."""
    if cfg.synthetic_ok:
        synthetic = get_persona(user_id)
        if synthetic is not None:
            return synthetic
    if pilot is not None and pilot.contains(user_id):
        return pilot_persona(user_id, name)
    return None
