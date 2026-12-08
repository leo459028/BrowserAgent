"""Redis live-stream ticket store. Skipped unless TEST_REDIS_URL is set (Compose: redis://localhost:16379/0)."""

import os
import time
import uuid

import pytest

from browser_agent.execution.control import ControlUnavailable
from browser_agent.execution.tickets import RedisTicketStore

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not set")


def test_ticket_is_single_use():
    store = RedisTicketStore(REDIS_URL)
    tid = str(uuid.uuid4())
    ticket = store.issue(tid, "tenant-1", "op@example.com", 30)
    assert store.consume(ticket) == {"task_id": tid, "tenant_id": "tenant-1", "email": "op@example.com"}
    assert store.consume(ticket) is None


def test_ticket_key_has_the_ttl():
    from redis import Redis

    store = RedisTicketStore(REDIS_URL)
    ticket = store.issue(str(uuid.uuid4()), "tenant-1", "op@example.com", 30)
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:ws-ticket:{ticket}")
    store.consume(ticket)
    assert 0 < ttl <= 30


def test_ticket_expires():
    store = RedisTicketStore(REDIS_URL)
    ticket = store.issue(str(uuid.uuid4()), "tenant-1", "op@example.com", 1)
    time.sleep(1.5)
    assert store.consume(ticket) is None


def test_unknown_ticket_is_none():
    assert RedisTicketStore(REDIS_URL).consume("no-such-ticket") is None


def test_unreachable_redis_raises_control_unavailable():
    store = RedisTicketStore("redis://127.0.0.1:1/0")
    with pytest.raises(ControlUnavailable):
        store.issue(str(uuid.uuid4()), "tenant-1", "op@example.com", 30)
    with pytest.raises(ControlUnavailable):
        store.consume("anything")
