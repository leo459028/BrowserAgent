"""Redis control channel and live hub. Skipped unless TEST_REDIS_URL is set (Compose: redis://localhost:16379/0)."""

import json
import os
import subprocess
import sys
import time
import uuid

import pytest

from browser_agent.execution.control import ControlUnavailable, RedisControlChannel
from browser_agent.execution.live import RedisLiveHub
from browser_guard import ControlCommand
from tests.platform import control_live_cases as cases

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not set")


async def test_commands_arrive_in_order_and_are_drained_once():
    await cases.commands_arrive_in_order_and_are_drained_once(RedisControlChannel(REDIS_URL))


async def test_send_from_another_thread_wakes_receive():
    await cases.send_from_another_thread_wakes_receive(RedisControlChannel(REDIS_URL))


async def test_receive_with_zero_timeout_returns_immediately():
    await cases.receive_with_zero_timeout_returns_immediately(RedisControlChannel(REDIS_URL))


async def test_clear_drops_pending_commands():
    await cases.clear_drops_pending_commands(RedisControlChannel(REDIS_URL))


async def test_frame_payload_has_the_ui_keys_and_step_number():
    await cases.frame_payload_has_the_ui_keys_and_step_number(RedisLiveHub(REDIS_URL))


async def test_paused_frame_is_labelled_human_takeover():
    await cases.paused_frame_is_labelled_human_takeover(RedisLiveHub(REDIS_URL))


async def test_subscriber_gets_the_latest_frame_first_then_events():
    await cases.subscriber_gets_the_latest_frame_first_then_events(RedisLiveHub(REDIS_URL))


async def test_command_keys_expire():
    from redis import Redis

    channel = RedisControlChannel(REDIS_URL)
    tid = str(uuid.uuid4())
    channel.send(tid, ControlCommand("pause"))
    ttl = Redis.from_url(REDIS_URL).ttl(f"ba:control:{tid}")
    channel.clear(tid)
    assert 0 < ttl <= 3600


async def test_unreachable_redis_raises_control_unavailable():
    with pytest.raises(ControlUnavailable):
        RedisControlChannel("redis://127.0.0.1:1/0").send(str(uuid.uuid4()), ControlCommand("pause"))
    with pytest.raises(ControlUnavailable):
        RedisLiveHub("redis://127.0.0.1:1/0").latest_frame(str(uuid.uuid4()))


def _wait_for(path, predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            types = [json.loads(line)["type"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if predicate(types):
                return types
        time.sleep(0.05)
    raise AssertionError(f"timed out; events so far: {path.read_text(encoding='utf-8') if path.exists() else None}")


def test_pause_sent_from_this_process_is_seen_by_a_session_in_another(site, tmp_path):  # spec section 12
    task_id = str(uuid.uuid4())
    events = tmp_path / "events.jsonl"
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.platform.redis_session_child", task_id, site.allowed + "/index.html",
         REDIS_URL, str(events)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(["src", "."])},
    )
    try:
        channel = RedisControlChannel(REDIS_URL)
        _wait_for(events, lambda t: "action.completed" in t)
        channel.send(task_id, ControlCommand("pause", {"reason": "cross-process"}, operator="op@example.com"))
        _wait_for(events, lambda t: "control.paused" in t)
        channel.send(task_id, ControlCommand("human_action", {"action": "press", "key": "Tab"}, operator="op@example.com"))
        _wait_for(events, lambda t: "human.action" in t)
        channel.send(task_id, ControlCommand("resume", {}, operator="op@example.com"))
        assert child.wait(timeout=60) == 0
    finally:
        if child.poll() is None:
            child.kill()
        RedisControlChannel(REDIS_URL).clear(task_id)
    types = [json.loads(line)["type"] for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
    paused, human, resumed = types.index("control.paused"), types.index("human.action"), types.index("control.resumed")
    assert paused < human < resumed and types[-1] == "session.ended"
