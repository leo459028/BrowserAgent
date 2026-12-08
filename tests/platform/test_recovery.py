"""Stuck-task reaper: recover tasks whose worker died (v1.5.1 Task 2, spec 5.1)."""

import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import worker.consumer as consumer
from browser_agent import models
from browser_agent.api import is_replayable_dlq_task
from browser_agent.config import get_settings
from browser_agent.reliability import MemoryReliabilityStore
from browser_agent.services import recovery
from tests.platform.runner_helpers import audit_actions

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def settings():
    return SimpleNamespace(
        stuck_task_grace_seconds=60, stuck_queued_seconds=900, stuck_task_sweep_interval_seconds=30,
        max_task_retries=2, dlq_topic="agent.tasks.dlq", kafka_bootstrap_servers="",
        worker_service_id="worker-test", reliability_store="memory",
    )


@pytest.fixture
def store():
    return MemoryReliabilityStore()


@pytest.fixture
def published():
    return []


@pytest.fixture
def publish(published):
    def _publish(task):
        published.append(str(task.id))
    return _publish


@pytest.fixture(autouse=True)
def dlq_events(monkeypatch):
    events = []
    monkeypatch.setattr(recovery, "_publish_dlq_event", lambda settings, task_id, payload: events.append(payload))
    return events


def _seed_stuck(db, seed_task, *, age_seconds=120, status="executing", reliability=None):
    task_id = seed_task(db, status=status, metadata={"reliability": {"attempt": 1, "run_id": "lost-run",
                                                                      **(reliability or {})}})
    with db() as s:
        task = s.get(models.Task, task_id)
        task.updated_at = NOW - timedelta(seconds=age_seconds)
        s.commit()
    return task_id


def _task(db, task_id):
    with db() as s:
        return s.get(models.Task, task_id)


def _sweep(db, publish, settings, store, now=NOW):
    with db() as s:
        return recovery.recover_stuck_tasks(s, publish, settings, store=store, now=now)


def test_task_with_live_lock_is_not_recovered(db, seed_task, publish, published, settings, store):
    task_id = _seed_stuck(db, seed_task)
    assert store.acquire_lock(f"task:{task_id}", "worker-test:abc", 300)
    result = _sweep(db, publish, settings, store)
    assert result["requeued"] == [] and published == []
    assert _task(db, task_id).status == "executing"


def test_task_inside_grace_period_is_not_recovered(db, seed_task, publish, published, settings, store):
    task_id = _seed_stuck(db, seed_task, age_seconds=10)
    result = _sweep(db, publish, settings, store)
    assert result["requeued"] == [] and published == []
    assert _task(db, task_id).status == "executing"


def test_stuck_task_is_requeued_with_bookkeeping(db, seed_task, publish, published, settings, store):
    task_id = _seed_stuck(db, seed_task)
    result = _sweep(db, publish, settings, store)
    assert set(result) == {"scanned", "requeued", "dead_lettered", "republished"}
    assert result["requeued"] == [str(task_id)] and result["dead_lettered"] == [] and result["scanned"] >= 1
    task = _task(db, task_id)
    reliability = task.metadata_["reliability"]
    assert task.status == "queued"
    assert "run_id" not in reliability
    assert reliability["recovered_count"] == 1
    assert datetime.fromisoformat(reliability["last_recovered_at"]) == NOW
    assert reliability["recovery_pending"] is True
    assert audit_actions(db, task_id).count("task.recovered") == 1
    assert published == [str(task_id)]
    assert store.acquire_lock(f"task:{task_id}", "probe", 1) is True


def test_lost_run_steps_are_marked_failed(db, seed_task, publish, settings, store):
    task_id = _seed_stuck(db, seed_task)
    with db() as s:
        for step_no, status in enumerate(["completed", "running", "created"], start=1):
            s.add(models.TaskStep(task_id=task_id, step_no=step_no, action_type="goto", instruction="x",
                                  status=status, input_data={}, output_data={"attempt": 1}))
        s.commit()
    _sweep(db, publish, settings, store)
    with db() as s:
        steps = sorted(s.execute(select(models.TaskStep).where(models.TaskStep.task_id == task_id)).scalars(),
                       key=lambda r: r.step_no)
        assert [r.status for r in steps] == ["completed", "failed", "failed"]
        assert [r.error_message for r in steps] == [None, "worker_lost", "worker_lost"]


def test_recovery_limit_sends_the_task_to_the_dlq(db, seed_task, publish, published, settings, store, dlq_events):
    task_id = _seed_stuck(db, seed_task, reliability={"recovered_count": settings.max_task_retries})
    result = _sweep(db, publish, settings, store)
    assert result["dead_lettered"] == [str(task_id)] and result["requeued"] == []
    task = _task(db, task_id)
    assert task.status == "failed"
    assert task.metadata_["reliability"]["dlq"]["error"]["type"] == "WorkerLost"
    assert "run_id" not in task.metadata_["reliability"]
    assert is_replayable_dlq_task(task)
    assert published == [] and len(dlq_events) == 1 and dlq_events[0]["error"]["type"] == "WorkerLost"


def test_lock_is_released_before_publish(db, seed_task, settings, store):
    task_id = _seed_stuck(db, seed_task)
    probes = []

    def publish(task):
        probes.append(store.acquire_lock(f"task:{task.id}", "probe", 1))

    _sweep(db, publish, settings, store)
    assert probes == [True]


def test_publish_failure_keeps_task_queued_and_next_sweep_publishes(db, seed_task, settings, store):
    task_id = _seed_stuck(db, seed_task)
    calls = []

    def publish(task):
        calls.append(str(task.id))
        if len(calls) == 1:
            raise RuntimeError("kafka down")

    _sweep(db, publish, settings, store)
    task = _task(db, task_id)
    assert task.status == "queued" and task.metadata_["reliability"]["publish_failed"] is True
    assert len(calls) == 1
    result = _sweep(db, publish, settings, store)
    assert calls == [str(task_id), str(task_id)] and result["republished"] == [str(task_id)]
    assert not _task(db, task_id).metadata_["reliability"].get("publish_failed")


def test_stale_queued_is_republished_once_per_window(db, seed_task, publish, published, settings, store):
    task_id = _seed_stuck(db, seed_task, status="queued", age_seconds=1000)
    first = _sweep(db, publish, settings, store)
    second = _sweep(db, publish, settings, store)
    assert first["republished"] == [str(task_id)] and second["republished"] == []
    assert published == [str(task_id)]
    task = _task(db, task_id)
    assert datetime.fromisoformat(task.metadata_["reliability"]["last_republished_at"]) == NOW


def test_two_sweeps_do_not_requeue_twice(db, seed_task, publish, published, settings, store):
    task_id = _seed_stuck(db, seed_task)
    first = _sweep(db, publish, settings, store)
    second = _sweep(db, publish, settings, store)
    assert first["requeued"] == [str(task_id)] and second["requeued"] == [] and second["republished"] == []
    assert published == [str(task_id)]
    assert _task(db, task_id).metadata_["reliability"]["recovered_count"] == 1


def _drive_worker(db, monkeypatch, task_id):
    attempts = []

    def fake_run_task(received_task_id, mark_failed_on_error, attempt=1, lock_lost=None):
        attempts.append(attempt)

    monkeypatch.setattr(consumer, "get_session_factory", lambda: db)
    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    consumer.handle_task_message({"task_id": str(task_id)}, get_settings())
    return attempts


def test_recovered_task_continues_attempt_numbers(db, seed_task, monkeypatch):
    task_id = seed_task(db, status="queued", metadata={"reliability": {"attempt": 2, "recovery_pending": True}})
    assert _drive_worker(db, monkeypatch, task_id) == [3]
    assert "recovery_pending" not in _task(db, task_id).metadata_["reliability"]


def test_dlq_replay_still_starts_at_attempt_one(db, seed_task, monkeypatch):
    task_id = seed_task(db, status="queued", metadata={"reliability": {"attempt": 2, "dlq": {"status": "replayed"}}})
    assert _drive_worker(db, monkeypatch, task_id) == [1]


def test_retries_after_recovery_keep_counting(monkeypatch):
    attempts = []

    def fake_run_task(task_id, mark_failed_on_error, attempt=1, lock_lost=None):
        attempts.append(attempt)
        if len(attempts) < 2:
            raise RuntimeError("temporary")

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    monkeypatch.setattr(consumer.time, "sleep", lambda seconds: None)
    consumer._run_task_with_retries(uuid.uuid4(), max_attempts=2, backoff_seconds=0, first_attempt=3)
    assert attempts == [3, 4]


def test_lost_lock_after_the_last_attempt_does_not_fail_or_dlq(monkeypatch):
    failed, dlq = [], []

    def fake_run_task(task_id, mark_failed_on_error, attempt=1, lock_lost=None):
        if attempt == 2:
            lock_lost.set()  # the heartbeat lost the lock during the last attempt
        raise RuntimeError("browser crashed")

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    monkeypatch.setattr(consumer, "mark_task_failed_by_id", lambda *a, **k: failed.append(a))
    monkeypatch.setattr(consumer, "_publish_dlq_event", lambda *a, **k: dlq.append(a))
    monkeypatch.setattr(consumer.time, "sleep", lambda seconds: None)
    consumer._run_task_with_retries(uuid.uuid4(), max_attempts=2, backoff_seconds=0)
    assert failed == [] and dlq == []


def _locked_task_reads(db):
    """Capture every ORM SELECT on tasks and whether it is FOR UPDATE (compiled for PostgreSQL)."""
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql

    reads = []

    def capture(state):
        if state.is_select and "FROM tasks" in str(state.statement):
            reads.append("FOR UPDATE" in str(state.statement.compile(dialect=postgresql.dialect())))

    event.listen(db, "do_orm_execute", capture)
    return reads


def test_reaper_rereads_the_executing_task_with_a_row_lock(db, seed_task, publish, settings, store):
    _seed_stuck(db, seed_task)
    reads = _locked_task_reads(db)
    result = _sweep(db, publish, settings, store)
    assert len(result["requeued"]) == 1
    assert True in reads  # the re-read before the write is SELECT ... FOR UPDATE


def test_reaper_rereads_the_stale_queued_task_with_a_row_lock(db, seed_task, publish, settings, store):
    _seed_stuck(db, seed_task, status="queued", age_seconds=1000)
    reads = _locked_task_reads(db)
    result = _sweep(db, publish, settings, store)
    assert len(result["republished"]) == 1
    assert True in reads


def test_reaper_skips_a_task_whose_run_finished_before_the_row_lock(db, seed_task, publish, published,
                                                                    settings, store, monkeypatch):
    # The dying run commits `completed` after the candidate query, before the reaper's locked re-read.
    task_id = _seed_stuck(db, seed_task)
    original = recovery._lock_task_row

    def finish_then_lock(session, tid):
        with db() as other:
            other.get(models.Task, tid).status = "completed"
            other.commit()
        return original(session, tid)

    monkeypatch.setattr(recovery, "_lock_task_row", finish_then_lock)
    result = _sweep(db, publish, settings, store)
    assert result["requeued"] == [] and published == []
    task = _task(db, task_id)
    assert task.status == "completed" and task.metadata_["reliability"]["run_id"] == "lost-run"


def test_duplicate_delivery_that_loses_the_lock_changes_nothing(db, seed_task, monkeypatch):
    reliability = {"attempt": 3, "run_id": "winner", "recovery_pending": True}
    task_id = seed_task(db, status="queued", metadata={"reliability": dict(reliability)})
    shared = MemoryReliabilityStore()
    assert shared.acquire_lock(f"task:{task_id}", "worker-local:winner", 300)
    calls = []
    monkeypatch.setattr(consumer, "get_session_factory", lambda: db)
    monkeypatch.setattr(consumer, "run_task", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: shared)
    consumer.handle_task_message({"task_id": str(task_id)}, get_settings())
    assert calls == []
    metadata = _task(db, task_id).metadata_
    assert metadata["reliability"] == reliability and "trace_context" not in metadata


def test_maybe_sweep_respects_interval_and_lease(monkeypatch, settings, store):
    sweeps = []
    monkeypatch.setattr(recovery, "get_reliability_store", lambda s=None: store)
    monkeypatch.setattr(recovery, "_run_sweep", lambda s, st: sweeps.append(1))

    start = time.monotonic() - 1000
    # reaper:sweep held by another worker: nothing is swept.
    assert store.acquire_lock("reaper:sweep", "reaper:other", 30)
    after_held = recovery.maybe_sweep(settings, last_sweep=start)
    assert sweeps == [] and after_held > start
    store.release_lock("reaper:sweep", "reaper:other")

    last = recovery.maybe_sweep(settings, last_sweep=start)
    assert sweeps == [1]
    again = recovery.maybe_sweep(settings, last_sweep=last)
    assert sweeps == [1] and again == last


def test_maybe_sweep_never_raises(monkeypatch, settings):
    def boom(s=None):
        raise RuntimeError("redis down")

    monkeypatch.setattr(recovery, "get_reliability_store", boom)
    assert isinstance(recovery.maybe_sweep(settings, last_sweep=time.monotonic() - 1000), float)


# --------------------------------------------------------------------------- final review fixes


@pytest.fixture
def approvals(monkeypatch):
    from browser_agent.execution.approval import MemoryApprovalBroker

    broker = MemoryApprovalBroker()
    monkeypatch.setattr(recovery, "get_approval_broker", lambda settings: broker, raising=False)
    return broker


def test_recovery_closes_the_lost_runs_pending_approval(db, seed_task, publish, settings, store, approvals):
    task_id = _seed_stuck(db, seed_task)
    approvals.put_pending(str(task_id), {"request_id": "old"}, 60)
    assert _sweep(db, publish, settings, store)["requeued"] == [str(task_id)]
    assert approvals.get_pending(str(task_id)) is None  # GET shows nothing until the new run asks
    assert approvals.decide(str(task_id), "old", {"approved": True, "approver": "a", "reason": ""}) is False


def test_recovery_survives_an_approval_broker_failure(db, seed_task, publish, settings, store, monkeypatch):
    from browser_agent.execution.control import ControlUnavailable

    class DownBroker:
        def get_pending(self, task_id):
            raise ControlUnavailable("redis down")

    monkeypatch.setattr(recovery, "get_approval_broker", lambda settings: DownBroker(), raising=False)
    task_id = _seed_stuck(db, seed_task)
    assert _sweep(db, publish, settings, store)["requeued"] == [str(task_id)]
    assert _task(db, task_id).status == "queued"


def test_dlq_replay_resets_the_recovery_keys(db, seed_task, monkeypatch):
    import browser_agent.api as api
    from browser_agent.auth import ActorContext
    from browser_agent.execution.control import MemoryControlChannel

    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: MemoryControlChannel())
    task_id = seed_task(db, status="failed", metadata={"reliability": {
        "attempt": 1, "recovered_count": 2, "recovery_pending": True, "last_recovered_at": NOW.isoformat(),
        "dlq": {"status": "pending", "error": {"type": "WorkerLost", "message": "x"}}}})
    with db() as s:
        task = s.get(models.Task, task_id)
        actor = ActorContext(user_id=uuid.uuid4(), tenant_id=task.tenant_id, email="op@example.com",
                             roles=("operator",))
        api.apply_dlq_replay(s, task, actor, "replay")
        s.commit()
    reliability = _task(db, task_id).metadata_["reliability"]
    assert "recovered_count" not in reliability and "recovery_pending" not in reliability
    assert reliability["dlq"]["status"] == "replayed" and reliability["attempt"] == 1
