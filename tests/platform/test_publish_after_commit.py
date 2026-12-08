"""A queued-task message is published only after the status change is committed.

The worker skips a task that is not `queued` when its message arrives and commits the offset, so a
message published before the commit can strand the task in `queued`. The fake bus below reads the
task through its own connection at publish time, as the worker does.
"""
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from browser_agent.db import Base
from tests.platform.conftest import TENANT

_TABLES = ["tenants", "users", "skills", "scheduled_tasks", "tasks", "task_steps", "task_artifacts", "evaluations",
           "audit_logs", "approvals"]


@pytest.fixture
def file_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ba.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[n] for n in _TABLES])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    with factory() as s:
        s.add(models.Tenant(id=TENANT, name="test"))
        s.commit()
    yield factory
    engine.dispose()


class WorkerViewBus:
    """Records the task status a worker would read when each message is published."""

    def __init__(self, factory, fail=False):
        self.factory = factory
        self.fail = fail
        self.seen = []

    def publish(self, topic, key, payload):
        if self.fail:
            raise RuntimeError("kafka unavailable")
        with self.factory() as s:
            task = s.execute(select(models.Task).where(models.Task.id == uuid.UUID(payload["task_id"]))).scalar_one()
            self.seen.append((topic, task.status))


def headers(role):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000004"), tenant_id=TENANT,
                         email=f"{role}@example.com", roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


def seed(factory, status, metadata=None):
    task_id = uuid.uuid4()
    with factory() as s:
        s.add(models.Task(id=task_id, tenant_id=TENANT, title="t", instructions="i", status=status, risk_level="low",
                          metadata_=metadata or {}, correlation_id="c"))
        s.commit()
    return task_id


def client_for(factory, bus, monkeypatch):
    monkeypatch.setattr(api, "get_bus", lambda servers=None: bus)

    def session():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app = api.create_app()
    app.dependency_overrides[api.get_session] = session
    return TestClient(app)


DLQ_META = {"reliability": {"dlq": {"status": "pending", "attempts": 2}}}


def test_approve_publishes_after_the_queued_status_is_committed(file_db, monkeypatch):
    bus = WorkerViewBus(file_db)
    task_id = seed(file_db, "pending_approval")
    res = client_for(file_db, bus, monkeypatch).post(f"/v1/tasks/{task_id}/approve", headers=headers("approver"),
                                                     json={"note": "ok"})
    assert res.status_code == 200
    assert bus.seen == [("agent.tasks.queued", "queued")]


def test_failed_approve_publish_returns_the_task_to_pending_approval(file_db, monkeypatch):
    task_id = seed(file_db, "pending_approval")
    res = client_for(file_db, WorkerViewBus(file_db, fail=True), monkeypatch).post(
        f"/v1/tasks/{task_id}/approve", headers=headers("approver"), json={})
    assert res.status_code == 503
    with file_db() as s:
        task = s.get(models.Task, task_id)
        assert task.status == "pending_approval"
        actions = [a.action for a in s.execute(select(models.AuditLog).where(
            models.AuditLog.entity_id == str(task_id))).scalars()]
    assert "task.queue_publish_failed" in actions


def test_dlq_replay_publishes_after_the_queued_status_is_committed(file_db, monkeypatch):
    bus = WorkerViewBus(file_db)
    task_id = seed(file_db, "failed", DLQ_META)
    res = client_for(file_db, bus, monkeypatch).post(f"/v1/dlq/tasks/{task_id}/replay", headers=headers("operator"))
    assert res.status_code == 200
    assert bus.seen == [("agent.tasks.queued", "queued")]


def test_bulk_replay_publishes_after_the_queued_status_is_committed(file_db, monkeypatch):
    bus = WorkerViewBus(file_db)
    ids = [seed(file_db, "failed", DLQ_META) for _ in range(2)]
    res = client_for(file_db, bus, monkeypatch).post("/v1/dlq/tasks/bulk-replay", headers=headers("operator"),
                                                     json={"task_ids": [str(i) for i in ids]})
    assert res.status_code == 200 and len(res.json()["replayed"]) == 2
    assert bus.seen == [("agent.tasks.queued", "queued")] * 2
