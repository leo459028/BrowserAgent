"""Findings of the final whole-branch review, each reproduced before its fix."""
import time
import uuid

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import LOCAL_DEV_TENANT_ID, ActorContext, create_access_token, local_dev_actor_for_role
from browser_agent.execution.control import ControlCommand, MemoryControlChannel
from browser_agent.execution.live import MemoryLiveHub
from tests.platform.runner_helpers import default_settings, goto, load, run, use_plan


def test_dlq_replay_clears_a_stale_control_command(db, seed_task, monkeypatch):
    channel = MemoryControlChannel()
    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: channel)
    task_id = seed_task(db, plan=[{"action": "screenshot"}])
    channel.send(str(task_id), ControlCommand("abort", {}, operator="op@example.com"))
    session = db()
    task = session.get(models.Task, task_id)
    actor = ActorContext(user_id=uuid.uuid4(), tenant_id=task.tenant_id, email="op@example.com", roles=("operator",))
    api.apply_dlq_replay(session, task, actor, "replay")
    session.commit()
    session.close()
    import asyncio
    assert asyncio.run(channel.receive(str(task_id), 0)) == []


def test_live_stream_unsubscribes_when_the_viewer_disconnects(monkeypatch):
    """Against a real uvicorn server: a client that closes while no frame is flowing must not leak."""
    import asyncio
    import socket
    import threading

    import httpx
    import uvicorn
    import websockets

    hub = MemoryLiveHub()
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: hub)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    task = models.Task(id=uuid.uuid4(), tenant_id=LOCAL_DEV_TENANT_ID, title="t", instructions="i",
                       risk_level="low", status="executing")

    class OneTaskSession:
        def get(self, entity, eid):
            return task if entity is models.Task and eid == task.id else None

        def close(self):
            pass

    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: OneTaskSession()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        task_id = str(task.id)
        token = create_access_token(local_dev_actor_for_role("operator"))
        ticket = httpx.post(f"http://127.0.0.1:{port}/v1/tasks/{task_id}/live-stream/ticket",
                            headers={"Authorization": f"Bearer {token}"}).json()["ticket"]

        async def viewer():
            async with websockets.connect(f"ws://127.0.0.1:{port}/v1/tasks/{task_id}/live-stream?ticket={ticket}"):
                for _ in range(100):
                    if task_id in hub._subscribers:
                        break
                    await asyncio.sleep(0.02)
                assert task_id in hub._subscribers

        asyncio.run(viewer())
        deadline = time.monotonic() + 3
        while task_id in hub._subscribers and time.monotonic() < deadline:
            time.sleep(0.05)
        assert task_id not in hub._subscribers
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_task_without_sessions_runs_with_a_wrong_length_local_key(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site, settings=default_settings(kms_master_key="too-short"))
    task, _ = load(db, task_id)
    assert task.status == "completed"


def test_ticket_ttl_and_approval_timeout_must_be_positive():
    import pytest
    from pydantic import ValidationError

    from browser_agent.config import Settings

    for name in ("live_stream_ticket_ttl_seconds", "action_approval_timeout_seconds"):
        for bad in (0, -5):
            with pytest.raises(ValidationError):
                Settings(_env_file=None, **{name: bad})
        assert getattr(Settings(_env_file=None, **{name: 1}), name) == 1
