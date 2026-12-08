"""Redis approval broker. Skipped unless TEST_REDIS_URL is set (Compose: redis://localhost:16379/0)."""

import asyncio
import os
import threading
import time
import uuid

import pytest

from browser_agent.execution.approval import RedisApprovalBroker
from browser_agent.execution.control import ControlUnavailable

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not set")


def _record(request_id):
    return {"request_id": request_id, "kind": "fill", "value": "[SECRET]"}


def test_put_get_clear():
    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    assert broker.get_pending(tid) is None
    broker.put_pending(tid, _record("r1"), 60)
    assert broker.get_pending(tid) == _record("r1")
    broker.clear_pending(tid, "r1")
    assert broker.get_pending(tid) is None


def test_record_ttl_is_set():
    from redis import Redis

    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("r1"), 61)
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:approval:pending:{tid}")
    broker.clear_pending(tid, "r1")
    assert 0 < ttl <= 61


def test_decide_and_wait_across_two_instances():
    api_side, worker_side = RedisApprovalBroker(REDIS_URL), RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    worker_side.put_pending(tid, _record("r1"), 60)

    def decide_later():
        time.sleep(0.3)
        assert api_side.decide(tid, "r1", {"approved": True, "approver": "ap@example.com", "reason": "ok"})

    thread = threading.Thread(target=decide_later)
    thread.start()
    outcome = asyncio.run(worker_side.wait_decision(tid, "r1", 5))
    thread.join()
    worker_side.clear_pending(tid, "r1")
    assert outcome == {"approved": True, "approver": "ap@example.com", "reason": "ok"}


def test_decision_key_has_a_ttl():
    from redis import Redis

    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("r1"), 60)
    assert broker.decide(tid, "r1", {"approved": False, "approver": "a", "reason": "no"}) is True
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:approval:decision:{tid}:r1")
    broker.clear_pending(tid, "r1")
    assert 0 < ttl <= 600


def test_wait_times_out_with_none():
    broker = RedisApprovalBroker(REDIS_URL)
    started = time.monotonic()
    assert asyncio.run(broker.wait_decision(str(uuid.uuid4()), "r1", 1)) is None
    assert time.monotonic() - started < 3


def test_unknown_request_id_is_false():
    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    assert broker.decide(tid, "r1", {"approved": True}) is False
    broker.put_pending(tid, _record("r1"), 60)
    assert broker.decide(tid, "other", {"approved": True}) is False
    broker.clear_pending(tid, "r1")


def test_second_decision_is_refused_first_wins():
    a, b = RedisApprovalBroker(REDIS_URL), RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    a.put_pending(tid, _record("r1"), 60)
    assert a.decide(tid, "r1", {"approved": True, "approver": "first", "reason": ""}) is True
    assert b.decide(tid, "r1", {"approved": False, "approver": "second", "reason": "no"}) is False
    assert asyncio.run(b.wait_decision(tid, "r1", 1))["approver"] == "first"
    assert asyncio.run(b.wait_decision(tid, "r1", 0)) is None
    a.clear_pending(tid, "r1")


def test_decide_after_mark_expired_is_refused():
    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("r1"), 60)
    assert broker.mark_expired(tid, "r1") is True
    assert broker.decide(tid, "r1", {"approved": True}) is False
    broker.clear_pending(tid, "r1")
    other = str(uuid.uuid4())
    broker.put_pending(other, _record("r2"), 60)
    assert broker.decide(other, "r2", {"approved": True}) is True
    assert broker.mark_expired(other, "r2") is False  # the decision won: the gate must read it
    broker.clear_pending(other, "r2")


def test_clear_pending_only_removes_its_own_request():  # final review 1(b)
    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("new"), 60)
    broker.clear_pending(tid, "old")
    assert broker.get_pending(tid) == _record("new")
    broker.clear_pending(tid, "new")
    assert broker.get_pending(tid) is None


def test_reaper_closes_the_lost_runs_pending_approval(db, seed_task):  # final review 1(a)
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from browser_agent import models
    from browser_agent.reliability import MemoryReliabilityStore
    from browser_agent.services import recovery

    now = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
    task_id = seed_task(db, status="executing", metadata={"reliability": {"attempt": 1, "run_id": "lost-run"}})
    with db() as s:
        s.get(models.Task, task_id).updated_at = now - timedelta(seconds=120)
        s.commit()
    broker = RedisApprovalBroker(REDIS_URL)
    broker.put_pending(str(task_id), _record("old"), 60)
    settings = SimpleNamespace(stuck_task_grace_seconds=60, stuck_queued_seconds=900, max_task_retries=2,
                               dlq_topic="agent.tasks.dlq", kafka_bootstrap_servers="",
                               reliability_store="redis", redis_url=REDIS_URL)
    with db() as s:
        result = recovery.recover_stuck_tasks(s, lambda task: None, settings, store=MemoryReliabilityStore(), now=now)
    assert result["requeued"] == [str(task_id)]
    assert broker.get_pending(str(task_id)) is None
    assert broker.decide(str(task_id), "old", {"approved": True, "approver": "a", "reason": ""}) is False


def test_client_has_a_socket_timeout_above_the_blpop_slice():
    from browser_agent.execution import approval

    broker = RedisApprovalBroker(REDIS_URL)
    timeout = broker.client.connection_pool.connection_kwargs["socket_timeout"]
    assert timeout == approval.REDIS_SOCKET_TIMEOUT_SECONDS > approval._BLOCK_SLICE


def test_unreachable_redis_raises_control_unavailable():
    broker = RedisApprovalBroker("redis://127.0.0.1:1/0")
    with pytest.raises(ControlUnavailable):
        broker.get_pending("t")
    with pytest.raises(ControlUnavailable):
        broker.put_pending("t", _record("r1"), 60)
    with pytest.raises(ControlUnavailable):
        broker.decide("t", "r1", {"approved": True})
    with pytest.raises(ControlUnavailable):
        asyncio.run(broker.wait_decision("t", "r1", 1))
