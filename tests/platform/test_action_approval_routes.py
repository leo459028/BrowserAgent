"""GET/POST /v1/tasks/{id}/action-approval and abort while an approval is pending."""

import uuid

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.execution.approval import MemoryApprovalBroker
from browser_agent.execution.control import ControlUnavailable, MemoryControlChannel
from browser_agent.execution.live import MemoryLiveHub
from tests.platform.test_control_routes import FakeSession, headers

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_TENANT = uuid.UUID("00000000-0000-0000-0000-000000000009")


def _record(request_id="req-1"):
    return {"request_id": request_id, "step_no": 2, "kind": "fill", "target": "#user", "original_target": None,
            "strategy": None, "confidence": None, "value": "alice", "url": "http://127.0.0.1/index.html",
            "reason": "plan step requires approval", "rule_id": "plan_step", "requested_at": 1.0,
            "expires_at": 301.0}


@pytest.fixture
def task():
    return models.Task(id=uuid.uuid4(), tenant_id=TENANT, title="t", instructions="i", risk_level="low",
                       status="executing")


@pytest.fixture
def fake_session(task):
    return FakeSession(task)


@pytest.fixture
def client(fake_session):
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: fake_session
    return TestClient(app)


@pytest.fixture
def broker(monkeypatch):
    b = MemoryApprovalBroker()
    monkeypatch.setattr(api, "get_approval_broker", lambda settings=None: b)
    return b


def _audits(fake_session):
    return [o for o in fake_session.added if isinstance(o, models.AuditLog)]


def test_get_without_pending_record(client, broker, task):
    r = client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers("approver"))
    assert r.status_code == 200 and r.json() == {"pending": False}


def test_get_with_seeded_record(client, broker, task):
    broker.put_pending(str(task.id), _record(), 60)
    for role in ("approver", "operator", "admin"):
        body = client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers(role)).json()
        assert body == {"pending": True, **_record()}, role


def test_operator_may_read_but_not_decide(client, broker, task):
    broker.put_pending(str(task.id), _record(), 60)
    assert client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers("operator")).status_code == 200
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("operator"),
                    json={"approved": True})
    assert r.status_code == 403
    assert client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers("creator")).status_code == 403


def test_approver_decides_and_is_audited(client, broker, task, fake_session):
    broker.put_pending(str(task.id), _record(), 60)
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("approver", "ap@example.com"),
                    json={"approved": True, "reason": "looks fine"})
    assert r.status_code == 200
    assert r.json() == {"resolved": True, "task_id": str(task.id), "request_id": "req-1", "approved": True}
    import asyncio
    outcome = asyncio.run(broker.wait_decision(str(task.id), "req-1", 1))
    assert outcome == {"approved": True, "approver": "ap@example.com", "reason": "looks fine"}
    audits = _audits(fake_session)
    assert [a.action for a in audits] == ["task.action_approved"]
    assert audits[0].payload == {"request_id": "req-1", "reason": "looks fine"}
    assert audits[0].actor == "ap@example.com"


def test_denial_is_audited(client, broker, task, fake_session):
    broker.put_pending(str(task.id), _record(), 60)
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("admin"),
                    json={"approved": False, "reason": "no"})
    assert r.status_code == 200 and r.json()["approved"] is False
    assert [a.action for a in _audits(fake_session)] == ["task.action_denied"]


def test_wrong_request_id_is_409(client, broker, task, fake_session):
    broker.put_pending(str(task.id), _record(), 60)
    r = client.post(f"/v1/tasks/{task.id}/action-approval/stale", headers=headers("approver"),
                    json={"approved": True})
    assert r.status_code == 409 and r.json() == {"detail": "no pending approval for this request"}
    assert _audits(fake_session) == []
    r = client.post(f"/v1/tasks/{uuid.uuid4()}/action-approval/req-1", headers=headers("approver"),
                    json={"approved": True})
    assert r.status_code == 404


def test_other_tenant_is_404(client, broker, task):
    task.tenant_id = OTHER_TENANT
    broker.put_pending(str(task.id), _record(), 60)
    assert client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers("approver")).status_code == 404
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("approver"),
                    json={"approved": True})
    assert r.status_code == 404
    assert client.get("/v1/tasks/not-a-uuid/action-approval", headers=headers("approver")).status_code == 404


class DownBroker:
    def get_pending(self, task_id):
        raise ControlUnavailable("redis down")

    def decide(self, task_id, request_id, outcome):
        raise ControlUnavailable("redis down")


def test_broker_down_is_503(client, monkeypatch, task):
    monkeypatch.setattr(api, "get_approval_broker", lambda settings=None: DownBroker())
    r = client.get(f"/v1/tasks/{task.id}/action-approval", headers=headers("approver"))
    assert r.status_code == 503
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("approver"),
                    json={"approved": True})
    assert r.status_code == 503


def test_abort_with_pending_record_denies_it_as_aborted(client, broker, task, monkeypatch):
    channel, hub = MemoryControlChannel(), MemoryLiveHub()
    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: channel)
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: hub)
    broker.put_pending(str(task.id), _record(), 60)
    r = client.post(f"/v1/tasks/{task.id}/abort", headers=headers("operator", "op@example.com"))
    assert r.status_code == 200
    import asyncio
    outcome = asyncio.run(broker.wait_decision(str(task.id), "req-1", 1))
    assert outcome == {"approved": False, "approver": "op@example.com", "reason": "aborted", "aborted": True}


def test_second_decision_is_409(client, broker, task, fake_session):
    broker.put_pending(str(task.id), _record(), 60)
    first = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("approver", "a@example.com"),
                        json={"approved": True})
    second = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("admin", "b@example.com"),
                         json={"approved": False, "reason": "no"})
    assert first.status_code == 200 and second.status_code == 409
    assert [a.action for a in _audits(fake_session)] == ["task.action_approved"]


def test_decision_route_never_sets_the_abort_marker(client, broker, task):
    broker.put_pending(str(task.id), _record(), 60)
    r = client.post(f"/v1/tasks/{task.id}/action-approval/req-1", headers=headers("approver", "a@example.com"),
                    json={"approved": False, "reason": "aborted", "aborted": True})
    assert r.status_code == 200
    import asyncio
    outcome = asyncio.run(broker.wait_decision(str(task.id), "req-1", 1))
    assert "aborted" not in outcome and outcome["reason"] == "aborted"


def test_abort_without_pending_record_still_works(client, broker, task, monkeypatch):
    channel, hub = MemoryControlChannel(), MemoryLiveHub()
    monkeypatch.setattr(api, "get_control_channel", lambda settings=None: channel)
    monkeypatch.setattr(api, "get_live_hub", lambda settings=None: hub)
    assert client.post(f"/v1/tasks/{task.id}/abort", headers=headers()).json()["aborted"] is True
