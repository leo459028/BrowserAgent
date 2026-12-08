from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from sqlalchemy import select

from browser_agent.config import get_settings
from browser_agent.db import get_session_factory
from browser_agent.execution.fencing import RunSuperseded
from browser_agent.kafka import get_bus
from browser_agent.metrics import TASK_DLQ
from browser_agent.reliability import get_reliability_store
from browser_agent.services.recovery import maybe_sweep
from browser_agent import models
from worker.runner import mark_task_failed_by_id, run_task

logger = logging.getLogger(__name__)

def main():
    settings = get_settings()
    bus = get_bus(settings.kafka_bootstrap_servers)

    # V1.3 優先權佇列與 Worker 資源池配置
    pool_type = getattr(settings, "worker_pool", "default").lower()
    if getattr(settings, "multi_priority_enabled", True):
        if pool_type == "high-only":
            topics = [settings.queue_high_topic]
        elif pool_type == "batch-only":
            topics = [settings.queue_batch_topic]
        else:
            topics = [settings.queue_high_topic, settings.queue_default_topic, settings.queue_batch_topic]
    else:
        topics = ["agent.tasks.queued"]

    consumer = bus.consumer(
        f"browser-agent-worker-{pool_type}",
        topics,
        max_poll_interval_ms=int(settings.worker_max_poll_interval_seconds) * 1000,
    )


    last_sweep = time.monotonic()
    while True:
        msg = consumer.poll(1.0)
        if msg is None:
            # Idle poll: the stuck-task reaper runs here, one worker per interval (reaper:sweep).
            last_sweep = maybe_sweep(settings, last_sweep=last_sweep)
            continue
        if msg.error():
            logger.warning("kafka message error", extra={"error": str(msg.error())})
            continue

        try:
            event = json.loads(msg.value().decode("utf-8"))
        except Exception as exc:
            logger.warning("undecodable task message", extra={"error": str(exc)})
            consumer.commit(msg)
            continue
        handle_task_message(event, settings)
        consumer.commit(msg)


def handle_task_message(event: dict, settings) -> None:
    """Run the task named by one queue message, if it is still `queued`. Never raises.

    A task recovered by the reaper carries ``reliability.recovery_pending``: the flag is cleared and
    the attempts continue from ``reliability.attempt + 1``. A DLQ replay has no flag and starts at 1.
    """
    task_id = None
    session: Session = get_session_factory()()
    try:
        task_id = uuid.UUID(event["task_id"])
        trace_context = event.get("trace_context") or {}
        task = session.execute(select(models.Task).where(models.Task.id == task_id)).scalar_one_or_none()
        if not task or task.status != "queued":
            return

        trace_id = trace_context.get("trace_id") or (task.correlation_id or "").replace("-", "") or "0" * 32
        parent_span_id = trace_context.get("span_id")
        from browser_agent.tracing import generate_span_id, get_trace_buffer, Span
        worker_span_id = generate_span_id()
        updated_trace_context = {
            "trace_id": trace_id,
            "span_id": worker_span_id,
            "parent_span_id": parent_span_id,
        }
        # No write here: the trace context and the recovery flag are written only once the task lock
        # is ours (_claim_task), so a duplicate delivery that loses the lock race changes nothing.
        session.rollback()

        logger.info(
            "worker received task",
            extra={
                "task_id": str(task_id),
                "correlation_id": event.get("correlation_id"),
                "trace_id": trace_id,
                "span_id": worker_span_id,
                "parent_span_id": parent_span_id,
                "event_name": "worker.task.received",
                "service_name": "browser-agent-worker",
                "service_version": getattr(settings, "app_version", "1.1.0"),
                "environment": getattr(settings, "app_env", "local"),
            },
        )
        worker_started = time.monotonic()
        _run_task_with_retries(task_id, max_attempts=settings.max_task_retries,
                               trace_context=updated_trace_context)
        get_trace_buffer().record(Span(
            name="worker.process_task",
            trace_id=trace_id,
            span_id=worker_span_id,
            parent_span_id=parent_span_id,
            service="browser-agent-worker",
            duration_ms=round((time.monotonic() - worker_started) * 1000, 2),
            status="ok",
            attributes={"task_id": str(task_id)},
        ))
    except Exception as exc:
        session.rollback()
        logger.exception("task execution failed", extra={"task_id": str(task_id), "error": str(exc)})
    finally:
        session.close()

_LOCK_OWNER_SUFFIX = uuid.uuid4().hex[:12]


def lock_owner() -> str:
    """The task-lock owner of this process: two workers sharing WORKER_SERVICE_ID still differ."""
    return f"{get_settings().worker_service_id}:{_LOCK_OWNER_SUFFIX}"


def _claim_task(task_id: uuid.UUID, trace_context: dict, first_attempt: int) -> int | None:
    """Under the task lock: merge the trace context into freshly read metadata and clear the recovery flag.

    Returns the first attempt number (``reliability.attempt + 1`` for a recovered task), or None when
    the task is no longer ``queued``. The row is read FOR UPDATE (PostgreSQL; SQLite ignores it).
    """
    session: Session = get_session_factory()()
    try:
        task = session.execute(
            select(models.Task).where(models.Task.id == task_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if task is None or task.status != "queued":
            return None
        metadata = {**(task.metadata_ or {}), "trace_context": trace_context}
        reliability = dict(metadata.get("reliability") or {})
        if reliability.pop("recovery_pending", False):
            first_attempt = int(reliability.get("attempt") or 0) + 1
            metadata["reliability"] = reliability
        task.metadata_ = metadata
        session.add(task)
        session.commit()
        return first_attempt
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _run_task_with_retries(task_id: uuid.UUID, max_attempts: int | None = None, backoff_seconds: float = 1.0,
                           first_attempt: int = 1, trace_context: dict | None = None):
    """Run attempts ``first_attempt … first_attempt + max_attempts - 1`` under the task lock.

    With ``trace_context`` (a queue message), the task is first claimed under the lock (_claim_task),
    which also decides the first attempt for a recovered task.
    """
    settings = get_settings()
    max_attempts = max_attempts or settings.max_task_retries
    worker_id = settings.worker_service_id
    worker_actor = f"service:{worker_id}"
    owner = lock_owner()
    lock_key = f"task:{task_id}"
    store = get_reliability_store(settings)
    if not store.acquire_lock(lock_key, owner, settings.task_lock_ttl_seconds):
        logger.info("task lock already held", extra={"task_id": str(task_id), "worker_id": owner})
        return

    started = time.monotonic()
    last_error = None
    heartbeat = _start_lock_heartbeat(store, lock_key, owner, settings.task_lock_ttl_seconds)
    lost = heartbeat[1] if heartbeat is not None else None
    try:
        if trace_context is not None:
            claimed = _claim_task(task_id, trace_context, first_attempt)
            if claimed is None:
                logger.info("task no longer queued; skipping", extra={"task_id": str(task_id)})
                return
            first_attempt = claimed
        last_attempt = first_attempt + max_attempts - 1
        for attempt in range(first_attempt, last_attempt + 1):
            if lost is not None and lost.is_set():
                # The lock may already belong to a recovery: do not claim the task again.
                logger.warning("task lock lost before attempt; stopping",
                               extra={"task_id": str(task_id), "attempt": attempt})
                return
            try:
                run_task(task_id, mark_failed_on_error=False, attempt=attempt, lock_lost=lost)
                return
            except RunSuperseded as exc:
                # Another owner (a recovery, a new run) has the task: no retry, no failure, no DLQ.
                logger.warning("task run superseded", extra={"task_id": str(task_id), "attempt": attempt,
                                                             "error": str(exc)})
                return
            except Exception as exc:
                last_error = exc
                logger.exception(
                    "task execution attempt failed",
                    extra={"task_id": str(task_id), "attempt": attempt, "error": str(exc)},
                )
                if attempt < last_attempt:
                    time.sleep(backoff_seconds * (attempt - first_attempt + 1))
        if lost is not None and lost.is_set():
            # The lock went during the last attempt: the task may belong to a recovery now.
            logger.warning("task lock lost after the last attempt; not marking failed",
                           extra={"task_id": str(task_id), "attempt": last_attempt})
            return
        final_error = last_error or RuntimeError("task execution failed")
        dlq_payload = _dlq_payload(settings, task_id, worker_id, max_attempts, final_error)
        mark_task_failed_by_id(
            task_id,
            final_error,
            duration_seconds=time.monotonic() - started,
            actor=worker_actor,
            dlq_payload=dlq_payload,
        )
        _publish_dlq_event(settings, task_id, dlq_payload)
        TASK_DLQ.inc()
        raise final_error
    finally:
        if heartbeat is not None:
            heartbeat[0].set()
        store.release_lock(lock_key, owner)


def _start_lock_heartbeat(
    store, lock_key: str, owner: str, ttl_seconds: int
) -> tuple[threading.Event, threading.Event] | None:
    """Renew the task lock every ttl/3 seconds (at least 1) until ``stop`` is set.

    Returns (stop, lost); ``lost`` is set the first time ``extend_lock`` reports the lock is not ours.
    """
    extend = getattr(store, "extend_lock", None)
    if extend is None:
        return None
    stop = threading.Event()
    lost = threading.Event()
    interval = max(ttl_seconds / 3, 1)

    def beat() -> None:
        while not stop.wait(interval):
            try:
                if not extend(lock_key, owner, ttl_seconds):
                    if not lost.is_set():
                        logger.warning("task lock lost", extra={"lock_key": lock_key, "worker_id": owner})
                    lost.set()
            except Exception as exc:
                logger.warning("task lock renewal failed", extra={"lock_key": lock_key, "error": str(exc)})

    threading.Thread(target=beat, name=f"lock-heartbeat-{lock_key}", daemon=True).start()
    return stop, lost


def _dlq_payload(settings, task_id: uuid.UUID, worker_id: str, attempts: int, exc: Exception) -> dict:
    return {
        "status": "pending",
        "topic": settings.dlq_topic,
        "worker_id": worker_id,
        "attempts": attempts,
        "failed_at": datetime.now(timezone.utc).isoformat(),
        "error": {
            "type": exc.__class__.__name__,
            "message": str(exc),
        },
        "task_id": str(task_id),
    }


def _publish_dlq_event(settings, task_id: uuid.UUID, dlq_payload: dict) -> None:
    try:
        bus = get_bus(settings.kafka_bootstrap_servers)
        bus.publish(settings.dlq_topic, str(task_id), {
            "event_id": str(uuid.uuid4()),
            "event_type": "task.dlq",
            **dlq_payload,
        })
    except Exception as exc:
        logger.exception("failed to publish dlq event", extra={"task_id": str(task_id), "error": str(exc)})

if __name__ == "__main__":
    main()
