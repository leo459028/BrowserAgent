"""Behaviour shared by the memory and Redis control channels and live hubs (one function per case)."""

from __future__ import annotations

import asyncio
import base64
import threading
import time
import uuid

from browser_agent.execution.steps import StepTracker
from browser_guard import ControlCommand

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


def new_id() -> str:
    return str(uuid.uuid4())


async def commands_arrive_in_order_and_are_drained_once(channel):
    tid = new_id()
    channel.send(tid, ControlCommand("pause", {"reason": "r"}, operator="op@example.com"))
    channel.send(tid, ControlCommand("human_action", {"action": "press", "key": "Tab"}, operator="op@example.com"))
    channel.send(tid, ControlCommand("resume", {}, operator="op@example.com"))
    got = await channel.receive(tid, 1.0)
    assert [c.type for c in got] == ["pause", "human_action", "resume"]
    assert got[0].operator == "op@example.com" and got[1].payload == {"action": "press", "key": "Tab"}
    assert await channel.receive(tid, 0) == []


async def send_from_another_thread_wakes_receive(channel):
    tid = new_id()
    threading.Timer(0.1, lambda: channel.send(tid, ControlCommand("abort", {"reason": "x"}))).start()
    started = time.monotonic()
    got = await channel.receive(tid, 1.0)
    assert [c.type for c in got] == ["abort"] and time.monotonic() - started < 0.5


async def receive_with_zero_timeout_returns_immediately(channel):
    started = time.monotonic()
    assert await channel.receive(new_id(), 0) == []
    assert time.monotonic() - started < 0.2


async def clear_drops_pending_commands(channel):
    tid = new_id()
    channel.send(tid, ControlCommand("pause"))
    channel.clear(tid)
    assert await channel.receive(tid, 0) == []


async def frame_payload_has_the_ui_keys_and_step_number(hub):
    tid = new_id()
    hub.tracker = StepTracker()
    hub.tracker.bind("r1", 3, "click")
    await hub.publish(tid, JPEG, {"url": "http://localhost/x", "paused": False, "request_id": "r1"})
    frame = hub.latest_frame(tid)
    assert set(frame) == {"type", "task_id", "timestamp", "step_no", "action", "url", "data", "paused"}
    assert (frame["type"], frame["task_id"], frame["step_no"], frame["action"]) == ("frame", tid, 3, "click")
    assert frame["data"] == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode("ascii")
    assert frame["paused"] is False and frame["url"] == "http://localhost/x"


async def paused_frame_is_labelled_human_takeover(hub):
    tid = new_id()
    hub.tracker = StepTracker()
    hub.tracker.bind("r1", 2, "wait")
    await hub.publish(tid, JPEG, {"url": "http://localhost/x", "paused": True, "request_id": None})
    frame = hub.latest_frame(tid)
    assert (frame["step_no"], frame["action"], frame["paused"]) == (2, "human_takeover", True)


async def subscriber_gets_the_latest_frame_first_then_events(hub):
    tid = new_id()
    hub.tracker = None
    await hub.publish(tid, JPEG, {"url": "u", "paused": False, "request_id": None})
    received = []

    async def consume():
        async for item in hub.subscribe(tid):
            received.append(item)
            if len(received) == 3:
                return

    consumer = asyncio.ensure_future(consume())
    await asyncio.sleep(0.5)
    hub.publish_event(tid, {"type": "takeover_state", "task_id": tid, "paused": True})
    await asyncio.sleep(0.2)
    await hub.publish(tid, JPEG, {"url": "u2", "paused": True, "request_id": None})
    await asyncio.wait_for(consumer, 5)
    assert [r["type"] for r in received] == ["frame", "takeover_state", "frame"]
    assert received[0]["url"] == "u" and received[2]["url"] == "u2"
