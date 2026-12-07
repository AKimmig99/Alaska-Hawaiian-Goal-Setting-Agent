"""The second line of defence: an export-time filter.

`AllowListProcessor` sits in front of every exporter on the private provider. Each finished span is
checked again against allowlist.yaml: its tracer, name, every attribute key and value, the resource,
and that it has no events, no links and no status description. A span that breaks any rule is
dropped whole and never reaches the exporter. That catches a span made by bypassing the wrapper.
A drop is logged by rule category only, never with the span's content.
"""

from __future__ import annotations

import logging

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

from .allowlist import AllowList

log = logging.getLogger("goal_coach.telemetry")


def span_violation(span: ReadableSpan, allow: AllowList, tracer_name: str) -> str | None:
    """The first rule a finished span breaks, as a category, or None."""
    scope = span.instrumentation_scope
    if scope is None or scope.name != tracer_name:
        return "tracer"
    if (v := allow.resource_violation(dict(span.resource.attributes))) is not None:
        return v
    if (v := allow.span_violation(span.name, dict(span.attributes or {}))) is not None:
        return v
    if span.events:
        return "events"
    if span.links:
        return "links"
    if span.status is not None and span.status.description:
        return "status_description"
    return None


class AllowListProcessor(SpanProcessor):
    def __init__(self, inner: SpanProcessor, allow: AllowList, tracer_name: str) -> None:
        self.inner = inner
        self.allow = allow
        self.tracer_name = tracer_name
        self.dropped = 0

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        self.inner.on_start(span, parent_context=parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        violation = span_violation(span, self.allow, self.tracer_name)
        if violation is not None:
            self.dropped += 1
            log.warning("telemetry dropped a span: %s", violation)
            return
        self.inner.on_end(span)

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)
