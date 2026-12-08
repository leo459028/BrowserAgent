"""Optional OpenTelemetry spans. Without opentelemetry-api installed this is a no-op.

The core ships no exporter: spans go to whatever tracer provider the host configured.
Span attributes never carry action arguments or targets.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from .errors import GuardError
from .types import ActionRequest

__all__ = ["action_span"]


@contextmanager
def action_span(request: ActionRequest, session_id: str) -> Iterator[Any]:
    try:
        from opentelemetry import trace
        from opentelemetry.trace import Status, StatusCode
    except ImportError:
        yield None
        return
    tracer = trace.get_tracer("browser_guard")
    with tracer.start_as_current_span(
        f"browser_guard.action:{request.kind}",
        attributes={
            "browser_guard.session_id": session_id,
            "browser_guard.request_id": request.id,
            "browser_guard.kind": request.kind,
            "browser_guard.source": request.source,
        },
        record_exception=False,  # exception text may describe page content
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except GuardError as exc:
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
