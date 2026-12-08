import threading
import time
import uuid

import pytest
from sqlalchemy.exc import OperationalError

import browser_guard.session as core_session
import worker.consumer as consumer
from browser_agent.config import get_settings
from browser_agent.execution.event_sink import SqlAlchemyEventSink
from browser_agent.reliability import MemoryReliabilityStore
from browser_agent.services.tasks import latest_attempt_steps
from browser_guard import ControlCommand
from tests.platform.runner_helpers import all_steps, audit_actions, default_settings, evaluation, goto, load, run, use_plan


class PreloadedChannel:
    """A control channel holding commands before the session starts."""

    def __init__(self, *commands):
        self.pending = list(commands)

    async def receive(self, session_id, timeout):
        items, self.pending = self.pending, []
        if not items and timeout > 0:
            import asyncio
            await asyncio.sleep(min(timeout, 0.05))
        return items


def test_failed_step_stops_the_run_and_fails_the_task(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "click", "target": "#does-not-exist"}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site, timeout_seconds=2, settings=default_settings(self_healing_enabled=False))
    task, steps = load(db, task_id)
    assert task.status == "failed" and [s.status for s in steps] == ["completed", "failed", "created"]
    assert task.metadata_["error"]["type"] and task.metadata_["error"]["step_no"] == 2
    ev = evaluation(db, task_id)
    assert ev.verdict == "fail" and float(ev.score) == 0
    assert ev.checks[0]["check"] == "execution_completed" and ev.checks[0]["step_no"] == 2
    assert "html" in {a.artifact_type for a in task.artifacts}
    assert "task.failed" in audit_actions(db, task_id) and "task.evaluated" in audit_actions(db, task_id)


def test_goto_outside_allowlist_fails_without_raising(db, seed_task, site, monkeypatch):
    plan = [{"action": "goto", "url": site.blocked + "/page2.html"}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "failed" and site.blocked in steps[0].error_message
    assert task.metadata_["error"]["type"] == "NavigationBlocked" and steps[1].status == "created"


def test_revoked_use_session_fails_the_task(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan, metadata={"use_session": "portal"})
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "VaultError"
    assert all(s.status == "created" for s in steps)


def test_pause_timeout_ends_as_aborted(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    channel = PreloadedChannel(ControlCommand("pause", {"reason": "look"}, operator="op@example.com"))
    run(db, task_id, site, control=channel, settings=default_settings(remote_takeover_timeout_seconds=1))
    task, steps = load(db, task_id)
    assert task.status == "aborted" and task.metadata_["abort_reason"] == "pause_timeout"
    assert task.metadata_["aborted"] is True and all(s.status == "created" for s in steps)
    assert "task.aborted" in audit_actions(db, task_id) and task.completed_at is not None


def test_browser_death_is_infrastructure(db, seed_task, site, monkeypatch):  # Review Focus 4
    plan = [goto(site), {"action": "wait", "ms": 10}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)

    async def kill_browser(page, request):
        await page.context.browser.close()
        await page.wait_for_timeout(10)

    monkeypatch.setitem(core_session.BUILTIN_EXECUTORS, "wait_for", kill_browser)
    with pytest.raises(Exception) as exc:
        run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "executing" and steps[1].output_data["error_type"] == "TargetClosedError", exc.value


def test_audit_sink_failure_is_infrastructure(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    original = SqlAlchemyEventSink.emit
    requested = []

    async def failing_emit(self, event):
        if event.type == "action.requested":
            requested.append(event)
            if len(requested) == 2:
                raise OperationalError("insert", {}, Exception("database down"))
        return await original(self, event)

    monkeypatch.setattr(SqlAlchemyEventSink, "emit", failing_emit)
    with pytest.raises(Exception):
        run(db, task_id, site)
    _, steps = load(db, task_id)
    assert [s.status for s in steps] == ["completed", "created", "created"]


def test_second_attempt_adds_rows_and_api_shows_the_latest(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    original = SqlAlchemyEventSink.note_step

    def crash_once(self, step_no, extra):
        if self.attempt == 1:
            raise RuntimeError("worker lost its database connection")
        return original(self, step_no, extra)

    monkeypatch.setattr(SqlAlchemyEventSink, "note_step", crash_once)
    with pytest.raises(RuntimeError):
        run(db, task_id, site, attempt=1)
    run(db, task_id, site, attempt=2)
    rows = all_steps(db, task_id)
    assert len(rows) == 2 * len(plan)
    assert {s.output_data["attempt"] for s in latest_attempt_steps(rows)} == {2}
    task, _ = load(db, task_id)
    assert task.status == "completed" and task.metadata_["reliability"]["attempt"] == 2


# --------------------------------------------------------------------------- worker level


def _settings(**update):
    return get_settings().model_copy(update=update)


def test_deterministic_failure_is_not_retried_or_sent_to_dlq(monkeypatch):
    calls, failed, dlq = [], [], []

    def fake_run_task(task_id, mark_failed_on_error, attempt, lock_lost=None):
        calls.append((task_id, mark_failed_on_error, attempt))

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    monkeypatch.setattr(consumer, "mark_task_failed_by_id", lambda *a, **k: failed.append(a))
    monkeypatch.setattr(consumer, "_publish_dlq_event", lambda *a, **k: dlq.append(a))
    task_id = uuid.uuid4()
    consumer._run_task_with_retries(task_id, max_attempts=3, backoff_seconds=0)
    assert calls == [(task_id, False, 1)] and failed == [] and dlq == []


def test_attempt_numbers_increase_across_retries(monkeypatch):
    seen = []

    def fake_run_task(task_id, mark_failed_on_error, attempt, lock_lost=None):
        seen.append(attempt)
        if attempt < 3:
            raise RuntimeError("browser crashed")

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: MemoryReliabilityStore())
    monkeypatch.setattr(consumer.time, "sleep", lambda s: None)
    consumer._run_task_with_retries(uuid.uuid4(), max_attempts=3, backoff_seconds=0)
    assert seen == [1, 2, 3]


def test_lock_is_extended_while_a_task_runs(monkeypatch):
    store = MemoryReliabilityStore()
    task_id = uuid.uuid4()
    observed = []

    def fake_run_task(tid, mark_failed_on_error, attempt, lock_lost=None):
        time.sleep(2.5)

    def probe():
        for at in (1.5, 2.2):
            time.sleep(at - (time.monotonic() - t0))
            observed.append(store.acquire_lock(f"task:{task_id}", "intruder", 1))

    monkeypatch.setattr(consumer, "run_task", fake_run_task)
    monkeypatch.setattr(consumer, "get_reliability_store", lambda settings=None: store)
    monkeypatch.setattr(consumer, "get_settings", lambda: _settings(task_lock_ttl_seconds=1))
    t0 = time.monotonic()
    prober = threading.Thread(target=probe)
    prober.start()
    consumer._run_task_with_retries(task_id, max_attempts=1, backoff_seconds=0)
    prober.join()
    assert observed == [False, False]
    assert store.acquire_lock(f"task:{task_id}", "next", 1) is True


def test_extend_lock_requires_the_owner():
    store = MemoryReliabilityStore()
    assert store.acquire_lock("k", "a", 5)
    assert store.extend_lock("k", "b", 5) is False
    assert store.extend_lock("k", "a", 5) is True
    assert store.release_lock("k", "a")
    assert store.extend_lock("k", "a", 5) is False


def test_consumer_uses_the_configured_max_poll_interval(monkeypatch):
    created = {}

    class FakeBus:
        def consumer(self, group_id, topics, max_poll_interval_ms=None):
            created["ms"] = max_poll_interval_ms
            raise SystemExit

    monkeypatch.setattr(consumer, "get_bus", lambda servers: FakeBus())
    monkeypatch.setattr(consumer, "get_settings", lambda: _settings(worker_max_poll_interval_seconds=1800))
    with pytest.raises(SystemExit):
        consumer.main()
    assert created["ms"] == 1800 * 1000
