"""The categorical attributes of a `coach.turn` span, worked out from the sessions before and after
the turn and the live coach's outcome. Categories and flags only, never text."""

from __future__ import annotations

from typing import Any


def fallback_category(reason: str | None) -> tuple[str | None, str | None]:
    """A fallback reason as (app.fallback_reason, app.guard_rule), both from fixed sets."""
    if reason is None:
        return None, None
    if reason.startswith("guard_"):
        return "guard", reason.removeprefix("guard_")
    if reason.startswith("refusal"):
        return "refusal", None
    if reason.startswith("api_error_"):
        return "api_error", None
    if reason.startswith("stop_"):
        return ("stop_max_tokens" if reason == "stop_max_tokens" else "stop_other"), None
    if reason in ("invalid_output", "input_invalid", "timeout", "rate_limited", "connection", "kill_switch"):
        return reason, None
    return "other", None


def side_events(attrs: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The audit events a turn's categories imply besides turn_completed: a live out-of-scope
    decline, a refusal, a handover to the scripted coach. Categories only, taken from `attrs`."""
    out: list[tuple[str, dict[str, Any]]] = []
    pick = lambda *keys: {k: attrs[k] for k in keys if k in attrs}  # noqa: E731
    if attrs.get("app.reply_kind") == "out_of_scope":
        out.append(("out_of_scope_declined", pick("app.step", "app.scope_category")))
    if attrs.get("app.fallback_reason") == "refusal":
        out.append(("refusal", pick("app.step", "app.fallback_reason")))
    if attrs.get("app.handover") is True:
        out.append(("handover_to_scripted", pick("app.step", "app.fallback_reason", "app.guard_rule")))
    return out


def turn_attributes(before: Any, after: Any, outcome: Any | None) -> dict[str, Any]:
    changed = after is not before
    attrs: dict[str, Any] = {"app.step": after.step, "app.changed": changed}
    if not changed:
        attrs["app.reply_kind"] = "unchanged"
    elif outcome is not None and outcome.source == "live":
        attrs["app.reply_kind"] = outcome.kind
        attrs["app.scope_category"] = outcome.scope_reason
    else:
        attrs["app.reply_kind"] = "scripted"
    if outcome is not None and outcome.source == "fallback":
        attrs["app.fallback_reason"], attrs["app.guard_rule"] = fallback_category(outcome.reason)
    was = before.live is not None and before.live.scripted_only
    now = after.live is not None and after.live.scripted_only
    attrs["app.handover"] = now and not was
    return {k: v for k, v in attrs.items() if v is not None}
