"""Live-stream WebSocket tickets, origin checks and the tenant check on live-frame (spec section 5.2)."""
import asyncio
import logging
import time
import uuid

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import LOCAL_DEV_TENANT_ID, ActorContext, create_access_token
from browser_agent.config import Settings, get_settings
from browser_agent.execution import tickets
from browser_agent.execution.control import ControlUnavailable
from browser_agent.execution.live import MemoryLiveHub
from browser_agent.execution.tickets import MemoryTicketStore, origin_allowed
from browser_agent.logging import TicketRedactionFilter

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_TENANT = uuid.UUID("00000000-0000-0000-0000-0000000000ff")
JPEG = b"\xff\xd8\xff\xe0fake"
META = {"url": "http://x", "paused": False, "request_id": None}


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

    def denials(self):
        return [a for a in self.added if isinstance(a, models.AuditLog) and a.action == "task.live_stream_denied"]


def headers(role="operator", email="op@example.com", tenant=TENANT):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000002"), tenant_id=tenant,
                         email=email, roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


@pytest.fixture
def task():
    return models.Task(id=uuid.uuid4(), tenant_id=TENANT, title="t", instructions="i", risk_level="low",
                       status="executing")


@pytest.fixture
def session(task):
    return FakeSession(task)


@pytest.fixture
def client(session):
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: session
    return TestClient(app)


@pytest.fixture
def memory_hub(monkeypatch):
    hub = MemoryLiveHub()
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: hub)
    return hub


@pytest.fixture
def store(monkeypatch):
    s = MemoryTicketStore()
    monkeypatch.setattr(api, "get_ticket_store", lambda settings=None: s)
    return s


def issue(client, task_id, **kw):
    r = client.post(f"/v1/tasks/{task_id}/live-stream/ticket", headers=headers(**kw))
    assert r.status_code == 200, r.text
    return r.json()["ticket"]


def assert_refused(client, url, **kw):
    with client.websocket_connect(url, **kw) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()  # the first message is the close: nothing was sent before it
    assert exc.value.code == 4401


def test_ticket_route_returns_a_ticket_for_the_tasks_tenant(client, store, task):
    r = client.post(f"/v1/tasks/{task.id}/live-stream/ticket", headers=headers())
    assert r.status_code == 200
    body = r.json()
    assert body["expires_in"] == 30
    assert isinstance(body["ticket"], str) and len(body["ticket"]) >= 40
    assert store.consume(body["ticket"]) == {"task_id": str(task.id), "tenant_id": str(TENANT),
                                             "email": "op@example.com"}


def test_ticket_route_404_for_another_tenant(client, store, task):
    r = client.post(f"/v1/tasks/{task.id}/live-stream/ticket", headers=headers(tenant=OTHER_TENANT))
    assert r.status_code == 404 and r.json()["detail"] == "task not found"


def test_ticket_route_503_when_the_store_is_down(client, monkeypatch, task):
    class DownStore:
        def issue(self, *args, **kwargs):
            raise ControlUnavailable("redis down")

    monkeypatch.setattr(api, "get_ticket_store", lambda settings=None: DownStore())
    r = client.post(f"/v1/tasks/{task.id}/live-stream/ticket", headers=headers())
    assert r.status_code == 503


def test_ticket_is_single_use():
    s = MemoryTicketStore()
    ticket = s.issue("t1", str(TENANT), "op@example.com", 30)
    assert s.consume(ticket) == {"task_id": "t1", "tenant_id": str(TENANT), "email": "op@example.com"}
    assert s.consume(ticket) is None


def test_ticket_expires():
    s = MemoryTicketStore()
    ticket = s.issue("t1", str(TENANT), "op@example.com", 1)
    time.sleep(1.1)
    assert s.consume(ticket) is None


def test_get_ticket_store_selects_memory_by_default(monkeypatch):
    # The default, not the ambient environment (the api container sets RELIABILITY_STORE=redis).
    monkeypatch.delenv("RELIABILITY_STORE", raising=False)
    assert isinstance(tickets.get_ticket_store(Settings(_env_file=None)), MemoryTicketStore)


def test_socket_without_ticket_is_closed_4401_and_audited(client, store, memory_hub, session, task):
    assert_refused(client, f"/v1/tasks/{task.id}/live-stream")
    [audit] = session.denials()
    assert audit.payload["reason"] == "ticket_missing"
    assert audit.tenant_id == LOCAL_DEV_TENANT_ID and audit.entity_id == str(task.id)


def test_socket_with_unknown_ticket_is_closed_4401(client, store, memory_hub, session, task):
    assert_refused(client, f"/v1/tasks/{task.id}/live-stream?ticket=not-a-ticket")
    [audit] = session.denials()
    assert audit.payload["reason"] == "ticket_invalid"
    assert "not-a-ticket" not in str(audit.payload)


def test_socket_with_ticket_for_another_task_is_closed_4401(client, store, memory_hub, session, task):
    other = store.issue(str(uuid.uuid4()), str(OTHER_TENANT), "op@example.com", 30)
    assert_refused(client, f"/v1/tasks/{task.id}/live-stream?ticket={other}")
    [audit] = session.denials()
    assert audit.payload["reason"] == "ticket_task_mismatch"
    assert audit.tenant_id == OTHER_TENANT and audit.actor == "op@example.com"


def test_socket_with_foreign_origin_is_closed_4401(client, store, memory_hub, session, task):
    ticket = issue(client, task.id)
    assert_refused(client, f"/v1/tasks/{task.id}/live-stream?ticket={ticket}",
                   headers={"Origin": "https://evil.example"})
    [audit] = session.denials()
    assert audit.payload["reason"] == "origin"
    assert audit.payload["origin"] == "https://evil.example"


def test_socket_with_valid_ticket_streams_frames(client, store, memory_hub, session, task):
    asyncio.run(memory_hub.publish(str(task.id), JPEG, META))
    ticket = issue(client, task.id)
    with client.websocket_connect(f"/v1/tasks/{task.id}/live-stream?ticket={ticket}") as ws:
        frame = ws.receive_json()
    assert frame["type"] == "frame" and frame["url"] == "http://x"
    assert session.denials() == []


def test_socket_with_same_origin_header_streams_frames(client, store, memory_hub, task):
    asyncio.run(memory_hub.publish(str(task.id), JPEG, META))
    ticket = issue(client, task.id)
    with client.websocket_connect(f"/v1/tasks/{task.id}/live-stream?ticket={ticket}",
                                  headers={"Origin": "http://testserver"}) as ws:
        assert ws.receive_json()["type"] == "frame"


def test_reused_ticket_closes_second_socket_and_first_keeps_streaming(client, store, memory_hub, session, task):
    asyncio.run(memory_hub.publish(str(task.id), JPEG, META))
    ticket = issue(client, task.id)
    with client.websocket_connect(f"/v1/tasks/{task.id}/live-stream?ticket={ticket}") as first:
        assert first.receive_json()["url"] == "http://x"  # subscribed
        assert_refused(client, f"/v1/tasks/{task.id}/live-stream?ticket={ticket}")
        asyncio.run(memory_hub.publish(str(task.id), JPEG, {**META, "url": "http://y"}))
        assert first.receive_json()["url"] == "http://y"
    [audit] = session.denials()
    assert audit.payload["reason"] == "ticket_invalid"


def test_auth_disabled_still_requires_a_ticket(client, store, memory_hub, monkeypatch, task):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    get_settings.cache_clear()
    try:
        r = client.post(f"/v1/tasks/{task.id}/live-stream/ticket")
        assert r.status_code == 200
        assert store.consume(r.json()["ticket"])["tenant_id"] == str(LOCAL_DEV_TENANT_ID)
        assert_refused(client, f"/v1/tasks/{task.id}/live-stream")
    finally:
        monkeypatch.delenv("AUTH_ENABLED")
        get_settings.cache_clear()


ALLOWED = "https://ops.example.com, http://localhost:8000"


@pytest.mark.parametrize("origin, host, allowed, expected", [
    (None, "localhost:8000", "", True),
    ("http://localhost:8000", "localhost:8000", "", True),
    ("http://LOCALHOST:8000", "localhost:8000", "", True),
    ("http://localhost:8001", "localhost:8000", "", False),
    ("https://evil.example", "localhost:8000", "", False),
    ("null", "localhost:8000", "", False),
    ("http://localhost:8000", None, "", False),
    (None, "api.internal", ALLOWED, True),
    ("https://ops.example.com", "api.internal", ALLOWED, True),
    ("HTTPS://OPS.EXAMPLE.COM/", "api.internal", ALLOWED, True),
    ("http://localhost:8000", "api.internal", ALLOWED, True),
    ("http://ops.example.com", "api.internal", ALLOWED, False),
    ("https://ops.example.com:8443", "api.internal", ALLOWED, False),
    ("https://evil.example", "api.internal", ALLOWED, False),
    ("http://api.internal", "api.internal", ALLOWED, False),
])
def test_origin_allowed_cases(origin, host, allowed, expected):
    assert origin_allowed(origin, host, allowed) is expected


def test_allowed_origins_setting_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("LIVE_STREAM_ALLOWED_ORIGINS", ALLOWED)
    monkeypatch.setenv("LIVE_STREAM_TICKET_TTL_SECONDS", "45")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.live_stream_ticket_ttl_seconds == 45
        assert origin_allowed("https://ops.example.com", "api.internal", settings.live_stream_allowed_origins)
        assert not origin_allowed("https://evil.example", "api.internal", settings.live_stream_allowed_origins)
    finally:
        monkeypatch.delenv("LIVE_STREAM_ALLOWED_ORIGINS")
        monkeypatch.delenv("LIVE_STREAM_TICKET_TTL_SECONDS")
        get_settings.cache_clear()
    assert get_settings().live_stream_ticket_ttl_seconds == 30
    assert get_settings().live_stream_allowed_origins == ""


def test_live_frame_404_for_another_tenant(client, memory_hub, task):
    asyncio.run(memory_hub.publish(str(task.id), JPEG, META))
    r = client.get(f"/v1/tasks/{task.id}/live-frame", headers=headers(tenant=OTHER_TENANT))
    assert r.status_code == 404 and r.json()["detail"] == "task not found"
    assert client.get(f"/v1/tasks/{task.id}/live-frame", headers=headers()).json()["frame_available"] is True


def test_ticket_never_appears_in_logs(client, store, memory_hub, task, caplog):
    caplog.set_level(logging.DEBUG)
    asyncio.run(memory_hub.publish(str(task.id), JPEG, META))
    ticket = issue(client, task.id)
    with client.websocket_connect(f"/v1/tasks/{task.id}/live-stream?ticket={ticket}") as ws:
        ws.receive_json()
    assert_refused(client, f"/v1/tasks/{task.id}/live-stream?ticket={ticket}")
    assert caplog.records  # the capture works (the HTTP middleware logs each request)
    assert ticket not in caplog.text
    assert all(ticket not in r.getMessage() for r in caplog.records)


def test_uvicorn_websocket_log_line_redacts_the_ticket():
    record = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, '%s - "WebSocket %s" %s',
                               ("127.0.0.1:5000", "/v1/tasks/t1/live-stream?ticket=s3cr3t-Ab_c&x=1", "[accepted]"),
                               None)
    assert TicketRedactionFilter().filter(record) is True
    message = record.getMessage()
    assert "s3cr3t-Ab_c" not in message
    assert "ticket=[REDACTED]&x=1" in message and message.endswith("[accepted]")
    assert len(record.args) == 3  # uvicorn's access formatter unpacks a fixed tuple
