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
    broker.clear_pending(tid)
    assert broker.get_pending(tid) is None


def test_record_ttl_is_set():
    from redis import Redis

    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("r1"), 61)
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:approval:pending:{tid}")
    broker.clear_pending(tid)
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
    worker_side.clear_pending(tid)
    assert outcome == {"approved": True, "approver": "ap@example.com", "reason": "ok"}


def test_decision_key_has_a_ttl():
    from redis import Redis

    broker = RedisApprovalBroker(REDIS_URL)
    tid = str(uuid.uuid4())
    broker.put_pending(tid, _record("r1"), 60)
    assert broker.decide(tid, "r1", {"approved": False, "approver": "a", "reason": "no"}) is True
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:approval:decision:{tid}:r1")
    broker.clear_pending(tid)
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
    broker.clear_pending(tid)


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
