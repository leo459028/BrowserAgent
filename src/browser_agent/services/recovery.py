"""Stuck-task reaper: recover tasks whose worker died (v1.5.1, spec 5.1).

A task is stuck when it is ``executing``, unchanged for ``stuck_task_grace_seconds`` and its task
lock is free; the reaper proves the lock is free by acquiring ``task:{id}`` itself (a live
worker's heartbeat keeps it). A recovered task loses ``reliability.run_id``, so the lost run, if
it still lives somewhere, discards its writes. Order: commit, release the lock, then publish: a
worker receiving the message while the reaper still held the lock would skip it.

A ``queued`` task unchanged for ``stuck_queued_seconds`` (or whose publish failed) with a free
lock is republished, at most once per window.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import models
from ..audit import write_audit
from ..db import get_session_factory
from ..execution.approval import get_approval_broker
from ..kafka import get_bus
from ..metrics import TASK_DLQ, TASKS_RECOVERED
from ..reliability import get_reliability_store
from .tasks import mark_task_failed, set_task_status

logger = logging.getLogger(__name__)

__all__ = ["REAPER_OWNER", "WorkerLost", "maybe_sweep", "recover_stuck_tasks"]

REAPER_OWNER = f"reaper:{uuid.uuid4().hex[:12]}"
REAPER_ACTOR = "service:reaper"
TASK_LOCK_SECONDS = 30
SWEEP_LOCK = "reaper:sweep"


class WorkerLost(RuntimeError):
    """The worker running this task stopped (its task lock expired) and the recovery limit was reached."""


def _reliability(task: models.Task) -> dict:
    return dict(((task.metadata_ or {}).get("reliability") or {}))


def _set_reliability(task: models.Task, reliability: dict) -> None:
    task.metadata_ = {**(task.metadata_ or {}), "reliability": reliability}


def _fail_lost_steps(session: Session, task: models.Task, now: datetime) -> int:
    # No run owns the task while the reaper holds its lock: every unfinished step belongs to a lost run.
    steps = session.execute(select(models.TaskStep).where(
        models.TaskStep.task_id == task.id, models.TaskStep.status.in_(("created", "running")))).scalars().all()
    for step in steps:
        step.status = "failed"
        step.error_message = "worker_lost"
        step.completed_at = now
        session.add(step)
    return len(steps)


def _dlq_payload(settings, task_id, attempts: int, exc: Exception, now: datetime) -> dict:
    # Same shape as worker.consumer._dlq_payload.
    return {
        "status": "pending",
        "topic": settings.dlq_topic,
        "worker_id": REAPER_OWNER,
        "attempts": attempts,
        "failed_at": now.isoformat(),
        "error": {"type": exc.__class__.__name__, "message": str(exc)},
        "task_id": str(task_id),
    }


def _publish_dlq_event(settings, task_id, dlq_payload: dict) -> None:
    try:
        get_bus(settings.kafka_bootstrap_servers).publish(settings.dlq_topic, str(task_id), {
            "event_id": str(uuid.uuid4()),
            "event_type": "task.dlq",
            **dlq_payload,
        })
    except Exception as exc:
        logger.exception("failed to publish dlq event", extra={"task_id": str(task_id), "error": str(exc)})


def _publish_or_flag(session: Session, task: models.Task, publish) -> bool:
    """Publish the task's queue message; on failure mark ``publish_failed`` so a later sweep retries."""
    try:
        publish(task)
        return True
    except Exception as exc:
        logger.warning("reaper publish failed", extra={"task_id": str(task.id), "error": str(exc)})
        try:
            reliability = _reliability(task)
            reliability["publish_failed"] = True
            _set_reliability(task, reliability)
            session.add(task)
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("failed to record reaper publish failure", extra={"task_id": str(task.id)})
        return False


def _close_lost_approval(settings, task_id) -> None:
    """Refuse decisions for the lost run's pending approval and clear it; best-effort, never raises.

    The new run asks again with a new request_id; until then GET shows nothing pending.
    """
    try:
        broker = get_approval_broker(settings)
        record = broker.get_pending(str(task_id))
        request_id = (record or {}).get("request_id")
        if request_id:
            broker.mark_expired(str(task_id), request_id)
            broker.clear_pending(str(task_id), request_id)
    except Exception as exc:
        logger.warning("reaper could not close the lost run's approval",
                       extra={"task_id": str(task_id), "error": type(exc).__name__})


def _lock_task_row(session: Session, task_id) -> models.Task | None:
    """Re-read the task FOR UPDATE, holding its row lock until this transaction ends.

    A dying run fences its final write with ``owns_run(..., for_update=True)``; taking the same row
    lock here serialises the two writers, so whichever commits second sees the other's change (and
    the status re-check below then skips the task). The guarantee holds on PostgreSQL; SQLite ignores
    FOR UPDATE (tests only).
    """
    return session.execute(
        select(models.Task).where(models.Task.id == task_id).with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _recover_executing(session, task, publish, settings, store, now, actor, result) -> None:
    lock_key = f"task:{task.id}"
    if not store.acquire_lock(lock_key, REAPER_OWNER, TASK_LOCK_SECONDS):
        return  # a live worker still holds it
    requeued = False
    dlq_payload = None
    try:
        locked = _lock_task_row(session, task.id)
        if locked is None or locked.status != "executing":
            session.rollback()
            return
        task = locked
        _close_lost_approval(settings, task.id)
        reliability = _reliability(task)
        recovered = int(reliability.get("recovered_count") or 0)
        lost_run_id = reliability.pop("run_id", None)
        steps_failed = _fail_lost_steps(session, task, now)
        if recovered < int(settings.max_task_retries):
            reliability.update(recovered_count=recovered + 1, last_recovered_at=now.isoformat(),
                               recovery_pending=True)
            reliability.pop("publish_failed", None)
            _set_reliability(task, reliability)
            set_task_status(session, task, "queued")
            task.updated_at = now
            write_audit(session, task.tenant_id, actor, "task.recovered", "task", str(task.id), {
                "recovered_count": recovered + 1, "lost_run_id": lost_run_id,
                "attempt": reliability.get("attempt"), "steps_failed": steps_failed,
                "reaper": REAPER_OWNER, "correlation_id": task.correlation_id,
            })
            session.commit()
            requeued = True
            result["requeued"].append(str(task.id))
            TASKS_RECOVERED.labels(outcome="requeued").inc()
        else:
            _set_reliability(task, reliability)
            exc = WorkerLost(f"worker lost; recovery limit reached ({recovered} recoveries)")
            payload = _dlq_payload(settings, task.id, int(reliability.get("attempt") or 1), exc, now)
            mark_task_failed(session, task, exc, actor=actor, dlq_payload=payload)
            session.commit()
            dlq_payload = payload
            result["dead_lettered"].append(str(task.id))
            TASKS_RECOVERED.labels(outcome="dead_lettered").inc()
    except Exception:
        session.rollback()
        logger.exception("reaper could not recover task", extra={"task_id": str(task.id)})
    finally:
        store.release_lock(lock_key, REAPER_OWNER)
    if requeued:
        _publish_or_flag(session, task, publish)
    elif dlq_payload is not None:
        _publish_dlq_event(settings, task.id, dlq_payload)
        TASK_DLQ.inc()


def _republish_queued(session, task, publish, store, now, result) -> None:
    lock_key = f"task:{task.id}"
    if not store.acquire_lock(lock_key, REAPER_OWNER, TASK_LOCK_SECONDS):
        return  # a worker is starting it
    stamped = False
    try:
        locked = _lock_task_row(session, task.id)
        if locked is None or locked.status != "queued":
            session.rollback()
            return
        task = locked
        reliability = _reliability(task)
        reliability["last_republished_at"] = now.isoformat()
        reliability.pop("publish_failed", None)
        _set_reliability(task, reliability)
        task.updated_at = now
        session.add(task)
        session.commit()
        stamped = True
    except Exception:
        session.rollback()
        logger.exception("reaper could not stamp queued task", extra={"task_id": str(task.id)})
    finally:
        store.release_lock(lock_key, REAPER_OWNER)
    if stamped and _publish_or_flag(session, task, publish):
        result["republished"].append(str(task.id))
        TASKS_RECOVERED.labels(outcome="republished").inc()


def recover_stuck_tasks(session: Session, publish, settings, *, store=None, now: datetime | None = None,
                        limit: int = 50, tenant_id=None, actor: str = REAPER_ACTOR) -> dict:
    """One reaper sweep. ``publish(task)`` sends the task's queue message (the approve path's shape).

    ``tenant_id`` limits the sweep to one tenant (the manual route); the worker sweeps all tenants.
    """
    store = store or get_reliability_store(settings)
    now = now or datetime.now(timezone.utc)
    result = {"scanned": 0, "requeued": [], "dead_lettered": [], "republished": []}

    executing = select(models.Task).where(
        models.Task.status == "executing",
        models.Task.updated_at < now - timedelta(seconds=int(settings.stuck_task_grace_seconds)),
    )
    queued = select(models.Task).where(
        models.Task.status == "queued",
        or_(
            models.Task.updated_at < now - timedelta(seconds=int(settings.stuck_queued_seconds)),
            models.Task.metadata_[("reliability", "publish_failed")].as_boolean() == True,  # noqa: E712
        ),
    )
    if tenant_id is not None:
        executing = executing.where(models.Task.tenant_id == tenant_id)
        queued = queued.where(models.Task.tenant_id == tenant_id)

    stuck = session.execute(executing.order_by(models.Task.updated_at).limit(limit)).scalars().all()
    result["scanned"] += len(stuck)
    for task in stuck:
        _recover_executing(session, task, publish, settings, store, now, actor, result)

    handled = set(result["requeued"]) | set(result["dead_lettered"])
    stale = [task for task in session.execute(queued.order_by(models.Task.updated_at).limit(limit)).scalars().all()
             if str(task.id) not in handled]
    result["scanned"] += len(stale)
    for task in stale:
        _republish_queued(session, task, publish, store, now, result)
    return result


def _run_sweep(settings, store) -> None:
    from ..orchestrator import publish_queued_task

    bus = get_bus(settings.kafka_bootstrap_servers)
    session = get_session_factory()()
    try:
        result = recover_stuck_tasks(
            session,
            lambda task: publish_queued_task(bus, task, settings, actor=REAPER_ACTOR, note="stuck-task recovery"),
            settings, store=store,
        )
        if result["requeued"] or result["dead_lettered"] or result["republished"]:
            logger.info("reaper sweep", extra={"reaper": REAPER_OWNER, **result})
    finally:
        session.close()


def maybe_sweep(settings, *, last_sweep: float) -> float:
    """Run a sweep when the interval has passed and this worker wins ``reaper:sweep``; never raises.

    Returns the new ``last_sweep`` (monotonic seconds). The sweep lock is kept until its TTL (the
    interval) runs out, so across workers one sweep happens per interval.
    """
    now = time.monotonic()
    try:
        interval = int(settings.stuck_task_sweep_interval_seconds)
        if now - last_sweep < interval:
            return last_sweep
        store = get_reliability_store(settings)
        if not store.acquire_lock(SWEEP_LOCK, REAPER_OWNER, max(interval, 1)):
            return now
        _run_sweep(settings, store)
    except Exception as exc:
        logger.exception("reaper sweep failed", extra={"error": str(exc)})
    return now
