import asyncio
import uuid

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from browser_agent.execution.control import ControlUnavailable, MemoryControlChannel
from browser_agent.execution.live import MemoryLiveHub

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
JPEG = b"\xff\xd8\xff\xe0fake"


class FakeSession:
    def __init__(self, task):
        self.task = task
        self.added = []

    def get(self, entity, eid):
        return self.task if entity is models.Task and eid == self.task.id else None

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass

    def close(self):
        pass


def headers(role="operator", email="op@example.com"):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000002"), tenant_id=TENANT,
                         email=email, roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


@pytest.fixture
def task():
    return models.Task(id=uuid.uuid4(), tenant_id=TENANT, title="t", instructions="i", risk_level="low",
                       status="executing")


@pytest.fixture
def client(task):
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: FakeSession(task)
    return TestClient(app)


@pytest.fixture
def memory_channel(monkeypatch):
    channel = MemoryControlChannel()
    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: channel)
    return channel


@pytest.fixture
def memory_hub(monkeypatch):
    hub = MemoryLiveHub()
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: hub)
    return hub


def stream_url(client, task_id):
    ticket = client.post(f"/v1/tasks/{task_id}/live-stream/ticket", headers=headers()).json()["ticket"]
    return f"/v1/tasks/{task_id}/live-stream?ticket={ticket}"


def drain(channel, task_id):
    return asyncio.run(channel.receive(str(task_id), 0))


def test_pause_interact_resume_abort_enqueue_commands_in_order(client, memory_channel, memory_hub, task):
    h = headers()
    assert client.post(f"/v1/tasks/{task.id}/pause", headers=h, json={"reason": "look"}).json()["paused"] is True
    body = {"action": "click", "x": 10.0, "y": 20.0}
    assert client.post(f"/v1/tasks/{task.id}/interact", headers=h, json=body).json()["queued"] is True
    assert client.post(f"/v1/tasks/{task.id}/resume", headers=h).json()["resumed"] is True
    assert client.post(f"/v1/tasks/{task.id}/abort", headers=h).json()["aborted"] is True
    commands = drain(memory_channel, task.id)
    assert [c.type for c in commands] == ["pause", "human_action", "resume", "abort"]
    assert commands[0].payload == {"reason": "look"}
    assert commands[1].payload == {"action": "click", "x": 10.0, "y": 20.0, "text": None, "key": None,
                                   "delta_x": None, "delta_y": None}
    assert commands[3].payload == {"reason": "Aborted by op@example.com"}
    assert {c.operator for c in commands} == {"op@example.com"}


def test_live_frame_returns_the_hub_frame(client, memory_hub, task):
    assert client.get(f"/v1/tasks/{task.id}/live-frame", headers=headers()).json()["frame_available"] is False
    asyncio.run(memory_hub.publish(str(task.id), JPEG, {"url": "http://x", "paused": False, "request_id": None}))
    body = client.get(f"/v1/tasks/{task.id}/live-frame", headers=headers()).json()
    assert body["frame_available"] is True and body["type"] == "frame" and body["url"] == "http://x"


def test_websocket_receives_frames_and_closes_on_aborted(client, memory_channel, memory_hub, task):
    asyncio.run(memory_hub.publish(str(task.id), JPEG, {"url": "http://x", "paused": False, "request_id": None}))
    with client.websocket_connect(stream_url(client, task.id)) as ws:
        assert ws.receive_json()["type"] == "frame"
        assert client.post(f"/v1/tasks/{task.id}/abort", headers=headers()).status_code == 200
        assert ws.receive_json()["type"] == "aborted"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


class DownChannel:
    def send(self, task_id, command):
        raise ControlUnavailable("redis down")


class DownHub:
    tracker = None

    def publish_event(self, task_id, payload):
        raise ControlUnavailable("redis down")

    def latest_frame(self, task_id):
        raise ControlUnavailable("redis down")

    async def subscribe(self, task_id):
        raise ControlUnavailable("redis down")
        yield  # pragma: no cover


def test_control_routes_return_503_when_the_channel_is_down(client, monkeypatch, task):  # Review Focus 5
    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: DownChannel())
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: DownHub())
    h = headers()
    for path, body in [("pause", {"reason": "x"}), ("interact", {"action": "press", "key": "Tab"}),
                       ("resume", None), ("abort", None)]:
        r = client.post(f"/v1/tasks/{task.id}/{path}", headers=h, json=body)
        assert r.status_code == 503 and r.json()["detail"] == "control channel unavailable", path
    r = client.get(f"/v1/tasks/{task.id}/live-frame", headers=h)
    assert r.status_code == 503


def test_websocket_closes_when_the_hub_is_down(client, monkeypatch, task):  # Review Focus 5
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: DownHub())
    with client.websocket_connect(stream_url(client, task.id)) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 1011
