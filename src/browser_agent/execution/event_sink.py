"""SqlAlchemyEventSink: writes task_steps, audit_logs and task_artifacts rows as core events arrive."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from browser_guard import SessionEvent

from .. import models
from ..audit import write_audit
from ..tracing import Span, generate_span_id, get_trace_buffer
from .fencing import RunSuperseded, owns_run
from .steps import StepTracker

__all__ = ["SqlAlchemyEventSink"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _media_type(artifact_type: str, content_type: str | None) -> str:
    if content_type:
        return content_type
    return {
        "screenshot": "image/png",
        "html": "text/html; charset=utf-8",
        "video": "video/webm",
        "trace": "application/zip",
        "storage_state": "application/json",
    }.get(artifact_type, "application/octet-stream")


class SqlAlchemyEventSink:
    """Implements the core EventSink port on the platform database.

    One database session, used synchronously inside ``emit`` and committed after every
    event. A database error propagates; the core turns it into ``AuditUnavailable``.
    """

    def __init__(
        self,
        session_factory,
        *,
        task_id: uuid.UUID,
        tenant_id: uuid.UUID,
        actor: str,
        correlation_id: str | None,
        attempt: int,
        tracker: StepTracker,
        step_ids: dict[int, uuid.UUID],
        backend: str,
        trace_context: dict | None = None,
        run_id: str | None = None,
    ) -> None:
        self._session = session_factory()
        self.run_id = run_id
        self.task_id = task_id
        self.tenant_id = tenant_id
        self.actor = actor
        self.correlation_id = correlation_id
        self.attempt = attempt
        self.tracker = tracker
        self.step_ids = dict(step_ids)
        self.backend = backend
        trace_context = trace_context or {}
        self.trace_id = trace_context.get("trace_id") or correlation_id or "0" * 32
        self.parent_span_id = trace_context.get("span_id")

        self.observations: list[dict] = []
        self.interventions: list[dict] = []
        self.healed: list[dict] = []
        self.human_actions = 0
        self.last_error: dict | None = None
        self.artifact_ids: dict[str, str] = {}
        self.artifacts: list[dict] = []  # every task_artifacts row written: type, uri, id, sha256, metadata
        self._targets: dict[str, str | None] = {}

    # ----------------------------------------------------------------- helpers

    def _step(self, step_no: int) -> models.TaskStep | None:
        step_id = self.step_ids.get(step_no)
        return self._session.get(models.TaskStep, step_id) if step_id is not None else None

    def _update_output(self, row: models.TaskStep, extra: dict) -> None:
        row.output_data = {**(row.output_data or {}), **extra}

    def _audit(self, action: str, payload: dict) -> None:
        write_audit(self._session, self.tenant_id, self.actor, action, "task", str(self.task_id), payload)

    @staticmethod
    def _request_id(event: SessionEvent) -> str | None:
        if event.type == "action.requested":
            return (event.payload.get("request") or {}).get("id")
        return event.payload.get("request_id")

    def _record_span(self, row: models.TaskStep, action: str, duration_ms: float, status: str) -> None:
        output = row.output_data or {}
        get_trace_buffer().record(Span(
            name=f"browser.step:{action}",
            trace_id=self.trace_id,
            span_id=output.get("span_id") or generate_span_id(),
            parent_span_id=self.parent_span_id,
            service="browser-agent-worker",
            end_time=_now().isoformat(),
            duration_ms=duration_ms,
            status=status,
            attributes={
                "task_id": str(self.task_id),
                "step_no": row.step_no,
                "action_type": row.action_type,
                "target": row.target,
                "attempt": self.attempt,
                "self_healed": bool(output.get("self_healed")),
            },
        ))

    # ----------------------------------------------------------------- port

    async def emit(self, event: SessionEvent) -> None:
        # The row lock lasts until this event's commit, so the event's rows are fenced by the check.
        if self.run_id is not None and not owns_run(self._session, self.task_id, self.run_id, for_update=True):
            self._session.rollback()
            raise RunSuperseded(f"task {self.task_id}: run {self.run_id} no longer owns the task")
        payload = event.payload or {}
        request_id = self._request_id(event)
        bound = self.tracker.step_for(request_id)
        step_no = bound[0] if bound else None

        try:
            if event.type == "artifact.written":
                self._artifact_written(event, payload)
            else:
                audit_payload = {**payload, "seq": event.seq, "session_id": event.session_id,
                                 "attempt": self.attempt, "correlation_id": self.correlation_id}
                if step_no is not None:
                    audit_payload["step_no"] = step_no
                self._audit(f"guard.{event.type}", audit_payload)
                self._apply(event, payload, request_id, bound)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _apply(self, event: SessionEvent, payload: dict, request_id: str | None, bound: tuple[int, str] | None) -> None:
        kind = event.type
        if kind == "action.requested" and request_id:
            self._targets[request_id] = (payload.get("request") or {}).get("target")
        if kind == "control.resumed":
            self.interventions.append({
                "operator": payload.get("operator"),
                "duration_seconds": payload.get("duration_seconds"),
                "resumed_at": _now().isoformat(),
            })
        elif kind == "human.action":
            self.human_actions += 1
        elif kind == "action.healed" and bound:
            self.healed.append({**payload, "step_no": bound[0]})

        if kind == "action.failed":
            self.last_error = {"type": payload.get("error_type") or "ActionFailed", "message": payload.get("error"),
                               "step_no": bound[0] if bound else None}
        elif kind == "action.decided" and payload.get("verdict") == "deny":
            self.last_error = {"type": "PolicyDenied", "message": payload.get("reason"),
                               "step_no": bound[0] if bound else None}
        elif kind == "navigation.blocked" and bound:
            self.last_error = {"type": "NavigationBlocked", "message": f"navigation blocked: {payload.get('url')}",
                               "step_no": bound[0]}
        elif kind == "approval.resolved" and not payload.get("approved"):
            # The core emits no action.failed for a denial or a timeout.
            self.last_error = {"type": "ApprovalTimeout" if payload.get("timed_out") else "ApprovalDenied",
                               "message": payload.get("reason"), "step_no": bound[0] if bound else None}

        if not bound:
            return
        step_no, action = bound
        row = self._step(step_no)
        if row is None:
            return
        if kind == "action.requested":
            row.status = "running"
            row.started_at = _now()
            self._update_output(row, {"attempt": self.attempt, "span_id": generate_span_id()})
        elif kind == "action.completed":
            healed = payload.get("healed")
            extra: dict[str, Any] = {"duration_ms": payload.get("duration_ms"), "value": payload.get("value")}
            if healed:
                extra.update(self_healed=True, self_healing=healed)
            uri = payload.get("artifact_uri")
            if uri and uri in self.artifact_ids:
                extra["screenshot_artifact_id"] = self.artifact_ids[uri]
            row.status = "completed"
            row.completed_at = _now()
            self._update_output(row, extra)
            observation = {"step_no": step_no, "action": action, "target": self._targets.get(request_id),
                           "duration_ms": payload.get("duration_ms"), "value": payload.get("value")}
            if healed:
                observation["self_healed"] = True
            self.observations.append(observation)
            self._record_span(row, action, float(payload.get("duration_ms") or 0.0), "ok")
        elif kind == "action.failed":
            row.status = "failed"
            row.error_message = payload.get("error")
            row.completed_at = _now()
            self._update_output(row, {"duration_ms": payload.get("duration_ms"), "error": payload.get("error"),
                                      "error_type": payload.get("error_type")})
            self.observations.append({"step_no": step_no, "action": action, "target": self._targets.get(request_id),
                                      "duration_ms": payload.get("duration_ms"), "error": payload.get("error")})
            self._record_span(row, action, float(payload.get("duration_ms") or 0.0), "error")
        elif (kind == "action.decided" and payload.get("verdict") == "deny") or kind == "navigation.blocked":
            row.status = "failed"
            row.error_message = payload.get("reason") or payload.get("url")
            row.completed_at = _now()
        elif kind == "approval.requested":
            self._update_output(row, {"approval": {"status": "pending"}})
        elif kind == "approval.resolved":
            approved = bool(payload.get("approved"))
            status = "approved" if approved else ("timed_out" if payload.get("timed_out") else "denied")
            self._update_output(row, {"approval": {"status": status, "approver": payload.get("approver"),
                                                   "reason": payload.get("reason")}})
            if not approved:
                row.status = "failed"
                row.error_message = payload.get("reason")
                row.completed_at = _now()

    def _artifact_written(self, event: SessionEvent, payload: dict) -> None:
        artifact_type = payload.get("artifact_type") or "unknown"
        unredacted = bool(payload.get("unredacted"))
        content_type = _media_type(artifact_type, payload.get("content_type"))
        redaction = (
            {"status": "not_applied", "strategy": "none"} if unredacted
            else {"status": "applied", "strategy": "browser_guard"}
        )
        audit = {
            "artifact_type": artifact_type,
            "uri": payload.get("uri"),
            "sha256": payload.get("sha256"),
            "content_type": content_type,
            "size_bytes": payload.get("size_bytes"),
            "backend": self.backend,
            "redaction": redaction,
            "correlation_id": self.correlation_id,
            "seq": event.seq,
            "attempt": self.attempt,
            "unredacted": unredacted,
        }
        if artifact_type == "storage_state":
            self._audit("task.artifact_written", audit)
            return
        step_id = None
        if artifact_type == "screenshot" and self.tracker.current is not None:
            step_id = self.step_ids.get(self.tracker.current[0])
        metadata = {
            "content_type": content_type,
            "media_type": content_type,
            "size_bytes": payload.get("size_bytes"),
            "backend": self.backend,
            "retention": {"policy": "default", "expires_at": None},
            "unredacted": unredacted,
            "redaction": redaction,
            "attempt": self.attempt,
        }
        row = models.TaskArtifact(
            id=uuid.uuid4(), task_id=self.task_id, step_id=step_id, artifact_type=artifact_type,
            uri=payload.get("uri") or "", sha256=payload.get("sha256"), metadata_=metadata,
        )
        self._session.add(row)
        self.artifact_ids[row.uri] = str(row.id)
        self.artifacts.append({"type": artifact_type, "uri": row.uri, "id": str(row.id), "sha256": row.sha256,
                               "content_type": content_type, "size_bytes": payload.get("size_bytes")})
        self._audit("task.artifact_written", audit)

    # ----------------------------------------------------------------- platform helpers

    def note_step(self, step_no: int, extra: dict) -> None:
        row = self._step(step_no)
        if row is None:
            return
        self._update_output(row, extra)
        self._session.commit()

    def close(self) -> None:
        self._session.close()
