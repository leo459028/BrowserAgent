"""Event sinks and the recorder that numbers, redacts and delivers session events."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Literal, Sequence

from .errors import AuditUnavailable
from .ports import EventSink
from .redaction import Redactor
from .types import SessionEvent

logger = logging.getLogger("browser_guard.events")

__all__ = ["STRUCTURAL_KEYS", "EventRecorder", "InMemoryEventSink", "JsonlEventSink"]

# Identifiers and enumerations in event payloads. They are never rewritten by literal
# secret replacement, so a short secret cannot corrupt the audit record.
STRUCTURAL_KEYS = frozenset({
    "id", "request_id", "kind", "verdict", "source", "status", "rule_id", "error_type", "artifact_type",
    "sha256", "content_type", "resource_type", "strategy", "engine", "budget", "action", "main_frame",
    "approved", "timed_out", "unredacted", "encrypted", "action_level_governed",
})


class InMemoryEventSink:
    """Keeps every event in a list. The default sink."""

    def __init__(self) -> None:
        self.events: list[SessionEvent] = []

    async def emit(self, event: SessionEvent) -> None:
        self.events.append(event)


class JsonlEventSink:
    """Appends one JSON line per event to a file and flushes after each line."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()

    def _append(self, line: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()

    async def emit(self, event: SessionEvent) -> None:
        async with self._lock:
            await asyncio.to_thread(self._append, event.to_json())


class EventRecorder:
    """Assigns a gapless seq, redacts the payload and hands the event to the sink.

    With audit_failure="block" a sink error raises AuditUnavailable; with "warn" it is
    logged and the event is returned anyway. seq advances in both cases.
    """

    def __init__(
        self,
        session_id: str,
        sink: EventSink,
        redactor: Redactor,
        audit_failure: Literal["block", "warn"] = "block",
        labels: dict[str, str] | None = None,
    ) -> None:
        if audit_failure not in ("block", "warn"):
            raise ValueError("audit_failure must be 'block' or 'warn'")
        self.session_id = session_id
        self.sink = sink
        self.redactor = redactor
        self.audit_failure = audit_failure
        self.labels = dict(labels or {})
        self._seq = 0

    async def emit(self, type: str, payload: dict, *, extra_secrets: Sequence[str] = ()) -> SessionEvent:
        self._seq += 1
        event = SessionEvent(
            session_id=self.session_id,
            seq=self._seq,
            ts=time.time(),
            type=type,
            payload=self.redactor.data(payload, extra_secrets, STRUCTURAL_KEYS),
            labels=dict(self.labels),
        )
        try:
            await self.sink.emit(event)
        except Exception as exc:
            if self.audit_failure == "block":
                raise AuditUnavailable(f"event sink failed to record {type}: {exc}") from exc
            logger.warning("event sink failed to record %s (seq %d): %s", type, event.seq, exc)
        return event
