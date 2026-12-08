"""Run ownership: unique lock owner, run id fencing, stop on lock loss (v1.5.1 Task 1)."""

import asyncio
import re
import threading
import time
import uuid

import pytest
from sqlalchemy import select

import worker.consumer as consumer
from browser_agent import models
from browser_agent.config import get_settings
from browser_agent.execution.control import MemoryControlChannel
from browser_agent.execution.event_sink import SqlAlchemyEventSink
from browser_agent.execution.fencing import LockGuardedControl, RunSuperseded
from browser_agent.execution.steps import StepTracker
from browser_agent.reliability import MemoryReliabilityStore
from browser_guard import ControlCommand
from tests.platform.conftest import TENANT, event
from tests.platform.runner_helpers import audit_actions, goto, run, use_plan


def _audit_count(db):
    with db() as s:
        return len(list(s.execute(select(models.AuditLog)).scalars()))


def _set_reliability(db, task_id, **values):
    with db() as s:
        task = s.get(models.Task, task_id)
        metadata = dict(task.metadata_ or {})
        metadata["reliability"] = {**(metadata.get("reliability") or {}), **values}
        task.metadata_ = metadata
        s.commit()


def test_lock_owner_is_unique_per_process_and_keeps_the_service_id():
    settings = get_settings()
    owner = consumer.lock_owner()
    assert owner.startswith(settings.worker_service_id + ":")
    assert consumer.lock_owner() == owner
    assert owner != f"{settings.worker_service_id}:{uuid.uuid4().hex[:12]}"


def test_same_service_id_cannot_extend_or_release_another_owners_lock():
    store = MemoryReliabilityStore()
    assert store.acquire_lock("task:x", "worker-local:a", 30)
    assert store.extend_lock("task:x", "worker-local:b", 30) is False
    assert store.release_lock("task:x", "worker-local:b") is False


def test_heartbeat_sets_lost_when_extend_fails():
    class _LosingStore:
        def extend_lock(self, key, owner, ttl_seconds):
            return False

    stop, lost = consumer._start_lock_heartbeat(_LosingStore(), "task:x", "worker-local:a", ttl_seconds=3)
    try:
        assert lost.wait(2.0)
    finally:
        stop.set()


def test_consumer_does_not_retry_or_dlq_a_superseded_run(monkeypatch):
    calls, failed, dlq = [], [], []

    def fake_run_task(task_id, mark_failed_on_error, attempt, lock_lost=None):
        calls.append((attempt, lock_lost))
        raise RunSuperseded("superseded")

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    monkeypatch.setattr(consumer, "mark_task_failed_by_id", lambda *a, **k: failed.append(a))
    monkeypatch.setattr(consumer, "_publish_dlq_event", lambda *a, **k: dlq.append(a))
    consumer._run_task_with_retries(uuid.uuid4(), max_attempts=3, backoff_seconds=0)
    assert len(calls) == 1 and isinstance(calls[0][1], threading.Event) and failed == [] and dlq == []


def test_guarded_control_injects_abort_after_lock_loss():
    inner = MemoryControlChannel()
    lost = threading.Event()
    control = LockGuardedControl(inner, lost)
    inner.send("s1", ControlCommand("pause", {"reason": "look"}))
    before = asyncio.run(control.receive("s1", 0))
    assert [c.type for c in before] == ["pause"]
    lost.set()
    after = asyncio.run(control.receive("s1", 0))
    assert len(after) == 1 and after[0].type == "abort" and after[0].payload == {"reason": "lock_lost"}


def test_runner_writes_run_id_when_execution_starts(db, seed_task, site, monkeypatch):
    plan = [goto(site)]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    with db() as s:
        run_id = s.get(models.Task, task_id).metadata_["reliability"]["run_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", run_id)


def test_sink_raises_run_superseded_when_run_id_changed(db, seed_task):
    task_id = seed_task(db, status="executing", metadata={"reliability": {"run_id": "a"}})
    sink = SqlAlchemyEventSink(
        db, task_id=task_id, tenant_id=TENANT, actor="service:test", correlation_id="corr", attempt=1,
        tracker=StepTracker(), step_ids={}, backend="local", run_id="a",
    )
    try:
        _set_reliability(db, task_id, run_id="b")
        before = _audit_count(db)
        with pytest.raises(RunSuperseded):
            asyncio.run(sink.emit(event("session.started", {})))
        assert _audit_count(db) == before
    finally:
        sink.close()


def test_superseded_run_leaves_the_task_untouched(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "wait", "ms": 1500}, {"action": "wait", "ms": 1500}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    errors = []

    def reaper():
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                with db() as s:
                    step = s.execute(select(models.TaskStep).where(
                        models.TaskStep.task_id == task_id, models.TaskStep.step_no == 2)).scalar_one_or_none()
                    if step is not None and step.status == "running":
                        break
                time.sleep(0.05)
            with db() as s:
                task = s.get(models.Task, task_id)
                metadata = dict(task.metadata_ or {})
                metadata["reliability"] = {k: v for k, v in (metadata.get("reliability") or {}).items()
                                           if k != "run_id"}
                task.metadata_ = metadata
                task.status = "queued"
                s.commit()
        except Exception as exc:  # surfaced by the main thread
            errors.append(exc)

    thread = threading.Thread(target=reaper)
    thread.start()
    with pytest.raises(RunSuperseded):
        run(db, task_id, site)
    thread.join()
    assert errors == []
    with db() as s:
        task = s.get(models.Task, task_id)
        assert task.status == "queued" and task.completed_at is None
    assert audit_actions(db, task_id).count("task.stale_run_discarded") == 1


def test_lock_loss_ends_the_run_as_superseded(db, seed_task, site, monkeypatch):
    plan = [goto(site)]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    lost = threading.Event()
    lost.set()
    with pytest.raises(RunSuperseded):
        run(db, task_id, site, lock_lost=lost)
    with db() as s:
        assert s.get(models.Task, task_id).status == "executing"
    with db() as s:
        row = s.execute(select(models.AuditLog).where(
            models.AuditLog.entity_id == str(task_id),
            models.AuditLog.action == "task.stale_run_discarded")).scalar_one()
        assert row.payload["reason"] == "lock_lost"
