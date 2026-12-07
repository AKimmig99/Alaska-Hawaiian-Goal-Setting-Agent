"""Keeps a person's id out of the logs of the libraries the SuccessFactors path runs through (a logging filter, not just a level).

- **httpx** prints `HTTP Request: GET https://…/Goal_7?$filter=userId eq '<id>'` at INFO: the host, path and status stay, the
  query (the signed-in person's PeopleSoft id) is dropped.
- **signxml** prints each SAML assertion, NameID included, at DEBUG, and **httpcore** prints connection detail: records of these
  below WARNING are dropped.

A level pin alone isn't enough: anyone can set a logger to DEBUG (an operator chasing a problem, a library that resets levels), and
a child logger (`signxml.processor`) isn't covered by a filter on its parent. So the filter sits on the loggers that exist and, at the
root handlers, on every record that reaches them, whichever logger made it. `install()` is idempotent and is called by create_app;
handlers added to the root logger later are covered the next time it runs. `uninstall()` exists for the negative-control test.
"""

from __future__ import annotations

import logging

import httpx

QUIET_BELOW_WARNING = ("signxml", "httpcore")
WATCHED = ("httpx", *QUIET_BELOW_WARNING)


def _is(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


class LeakGuard(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if _is(record.name, "httpx"):
            args = record.args
            if isinstance(args, tuple) and len(args) >= 2 and isinstance(args[1], httpx.URL) and args[1].query:
                record.args = (args[0], str(args[1].copy_with(query=None)) + "?<redacted>", *args[2:])
            return True
        if any(_is(record.name, q) for q in QUIET_BELOW_WARNING):
            return record.levelno >= logging.WARNING
        return True


GUARD = LeakGuard()


def _targets() -> list[logging.Filterer]:
    loggers = [lg for name, lg in list(logging.root.manager.loggerDict.items()) if isinstance(lg, logging.Logger) and any(_is(name, w) for w in WATCHED)]
    loggers += [logging.getLogger(w) for w in WATCHED]
    return [*loggers, *logging.getLogger().handlers]


def install() -> None:
    for target in _targets():
        if GUARD not in target.filters:
            target.addFilter(GUARD)
    for name in QUIET_BELOW_WARNING:
        logging.getLogger(name).setLevel(logging.WARNING)  # the cheap first line of defence; the filter is the guarantee


def uninstall() -> None:
    for target in _targets():
        target.removeFilter(GUARD)
