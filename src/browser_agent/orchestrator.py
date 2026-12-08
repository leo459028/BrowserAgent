from __future__ import annotations

import uuid
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from . import models
from .audit import write_audit
from .metrics import TASK_CREATED
from .planner import CALLER_PLANNER_METADATA, validate_caller_plan
from .policy import evaluate_task_policy
from .security import inspect_instructions
from .services.tasks import APPROVABLE_STATUSES, commit_then_publish, set_task_status, set_task_status_with_audit

class Orchestrator:
    def __init__(self, session: Session, bus):
        self.session = session
        self.bus = bus

    def create_task(
        self,
        tenant_id,
        created_by,
        payload: dict,
        correlation_id: str | None = None,
        actor_label: str | None = None,
        actor_payload: dict | None = None,
        idempotency_key: str | None = None,
        request_hash: str | None = None,
    ) -> models.Task:
        security = inspect_instructions(payload["instructions"])
        if not security.allowed:
            raise ValueError(security.reason)
        metadata = dict(payload.get("metadata", {}) or {})
        # The planner block describes where the plan came from; only the platform writes it.
        metadata.pop("planner", None)
        if "plan" in metadata:
            # A caller-supplied plan is validated before anything is written (PlanValidationError).
            from .config import get_settings

            metadata["plan"] = validate_caller_plan(
                metadata["plan"], max_timeout_ms=int(get_settings().task_timeout_seconds) * 1000)
            metadata["planner"] = dict(CALLER_PLANNER_METADATA)
        if idempotency_key or request_hash:
            reliability = dict(metadata.get("reliability") or {})
            if idempotency_key:
                reliability["idempotency_key"] = idempotency_key
            if request_hash:
                reliability["request_hash"] = request_hash
            metadata = {**metadata, "reliability": reliability}

        task = models.Task(
            tenant_id=tenant_id,
            created_by=created_by,
            title=payload["title"],
            instructions=payload["instructions"],
            priority=payload.get("priority", 0),
            risk_level=payload.get("risk_level", "low"),
            browser_engine=payload.get("browser_engine", "chromium"),
            matrix_id=payload.get("matrix_id"),
            status="created",
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            metadata_=metadata,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        self.session.add(task)
        self.session.flush()
        TASK_CREATED.inc()
        write_audit(
            self.session,
            tenant_id,
            actor_label or (str(created_by) if created_by else None),
            "task.created",
            "task",
            str(task.id),
            {"correlation_id": correlation_id, **(actor_payload or {})},
        )

        policy = evaluate_task_policy({
            "risk_level": task.risk_level,
            "metadata": task.metadata_,
            "instructions": task.instructions,
        })
        task.metadata_ = {
            **(task.metadata_ or {}),
            "policy": {
                "decision": "allowed" if policy.allowed else ("requires_approval" if policy.requires_approval else "denied"),
                "reason": policy.reason,
                "requires_approval": policy.requires_approval,
            },
        }
        self.session.add(task)
        if not policy.allowed and not policy.requires_approval:
            set_task_status_with_audit(
                self.session,
                task,
                "blocked",
                action="task.blocked",
                actor=actor_label or (str(created_by) if created_by else None),
                payload={
                    "reason": policy.reason,
                    "policy": task.metadata_["policy"],
                    "correlation_id": correlation_id,
                    **(actor_payload or {}),
                },
            )
        else:
            set_task_status_with_audit(
                self.session,
                task,
                "pending_approval",
                action="task.pending_approval",
                actor=actor_label or (str(created_by) if created_by else None),
                payload={
                    "reason": policy.reason,
                    "policy": task.metadata_["policy"],
                    "correlation_id": correlation_id,
                    **(actor_payload or {}),
                },
            )
        self.session.flush()

        self.bus.publish("agent.tasks.created", str(task.id), {
            "event_id": str(uuid.uuid4()),
            "event_type": "task.created",
            "task_id": str(task.id),
            "tenant_id": str(tenant_id),
            "created_by": str(created_by) if created_by else None,
            "correlation_id": correlation_id,
            **(actor_payload or {}),
        })
        return task

    def approve_task(
        self,
        task: models.Task,
        approved_by_user_id: uuid.UUID,
        approved_by_label: str,
        note: str | None,
        actor_payload: dict | None = None,
    ) -> models.Approval:
        if task.status not in APPROVABLE_STATUSES:
            raise ValueError(f"cannot approve task in status {task.status}")
        previous_status = task.status

        approval = models.Approval(task_id=task.id, approved_by=approved_by_label, note=note)
        task.approved_by = approved_by_user_id
        task.approved_at = datetime.now(timezone.utc)
        self.session.add(approval)
        self.session.add(task)
        write_audit(
            self.session,
            task.tenant_id,
            approved_by_label,
            "task.approved",
            "task",
            str(task.id),
            {
                "note": note,
                "correlation_id": getattr(task, "correlation_id", None),
                **(actor_payload or {}),
            },
        )
        set_task_status(
            self.session,
            task,
            "queued",
            {"queued_at": datetime.now(timezone.utc).isoformat()},
        )
        write_audit(
            self.session,
            task.tenant_id,
            approved_by_label,
            "task.queued",
            "task",
            str(task.id),
            {
                "note": note,
                "status": task.status,
                "correlation_id": getattr(task, "correlation_id", None),
                **(actor_payload or {}),
            },
        )
        self.session.flush()
        from .config import get_settings

        settings = get_settings()
        topic = queue_topic_for(task, settings)
        task_priority = getattr(task, "priority", 0) or 0

        task_meta = getattr(task, "metadata_", {}) or {}
        if isinstance(task_meta, dict):
            task.metadata_ = {
                **task_meta,
                "queue_topic": topic,
                "priority": task_priority,
            }
        self.session.add(task)
        event = queued_event(task, topic, approved_by=approved_by_label, note=note, actor_payload=actor_payload)
        commit_then_publish(self.session, task, lambda: self.bus.publish(topic, str(task.id), event),
                            revert_status=previous_status, actor=approved_by_label)
        return approval


def queue_topic_for(task: models.Task, settings) -> str:
    """V1.3 優先權佇列路由（priority > 0 走 high，priority < 0 走 batch，priority == 0 走預設 queued）"""
    task_priority = getattr(task, "priority", 0) or 0
    topic = settings.queue_default_topic
    if getattr(settings, "multi_priority_enabled", True):
        if task_priority > 0:
            topic = getattr(settings, "queue_high_topic", "agent.tasks.high")
        elif task_priority < 0:
            topic = getattr(settings, "queue_batch_topic", "agent.tasks.batch")
    return topic


def queued_event(task: models.Task, topic: str, *, approved_by: str | None, note: str | None,
                 actor_payload: dict | None = None) -> dict:
    """The `task.queued` message a worker consumes (task_id, trace context optional)."""
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": "task.queued",
        "task_id": str(task.id),
        "tenant_id": str(task.tenant_id),
        "priority": getattr(task, "priority", 0) or 0,
        "queue_topic": topic,
        "approved_by": approved_by,
        "note": note,
        "correlation_id": getattr(task, "correlation_id", None),
        **(actor_payload or {}),
    }


def publish_queued_task(bus, task: models.Task, settings, *, actor: str | None, note: str | None) -> None:
    """Publish a task's queue message with the approve path's topic choice and event shape."""
    topic = queue_topic_for(task, settings)
    bus.publish(topic, str(task.id), queued_event(task, topic, approved_by=actor, note=note))
