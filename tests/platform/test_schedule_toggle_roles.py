"""The Operations Center's schedule Pause / Resume button sends `PATCH {is_active}` as `operator`.

An operator may pause and resume a schedule (it can already list, run and evaluate schedules);
changing what a schedule runs (name, cron, concurrency policy, template) stays with creator / admin.
"""
import uuid

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from tests.platform.conftest import TENANT


def headers(role):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000005"), tenant_id=TENANT,
                         email=f"{role}@example.com", roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


@pytest.fixture
def schedule(db):
    sid = uuid.uuid4()
    with db() as s:
        s.add(models.ScheduledTask(id=sid, tenant_id=TENANT, name="nightly", cron_expression="0 2 * * *",
                                   is_active=True, task_template={"title": "t", "instructions": "i"}))
        s.commit()
    return sid


@pytest.fixture
def client(db):
    app = api.create_app()

    def session():
        s = db()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[api.get_session] = session
    return TestClient(app)


def active(db, sid):
    with db() as s:
        return s.get(models.ScheduledTask, sid).is_active


def test_operator_can_pause_and_resume_a_schedule(client, db, schedule):
    res = client.patch(f"/v1/scheduled-tasks/{schedule}", headers=headers("operator"), json={"is_active": False})
    assert res.status_code == 200 and active(db, schedule) is False
    res = client.patch(f"/v1/scheduled-tasks/{schedule}", headers=headers("operator"), json={"is_active": True})
    assert res.status_code == 200 and active(db, schedule) is True


@pytest.mark.parametrize("body", [{"cron_expression": "* * * * *"}, {"name": "x"}, {"concurrency_policy": "allow"},
                                  {"task_template": {"title": "x", "instructions": "y"}},
                                  {"is_active": False, "cron_expression": "* * * * *"}])
def test_operator_cannot_change_what_a_schedule_runs(client, db, schedule, body):
    res = client.patch(f"/v1/scheduled-tasks/{schedule}", headers=headers("operator"), json=body)
    assert res.status_code == 403
    assert active(db, schedule) is True


def test_creator_and_admin_still_edit_schedules(client, db, schedule):
    for role in ("creator", "admin"):
        res = client.patch(f"/v1/scheduled-tasks/{schedule}", headers=headers(role),
                           json={"cron_expression": "*/5 * * * *", "is_active": False})
        assert res.status_code == 200
    assert client.patch(f"/v1/scheduled-tasks/{schedule}", headers=headers("approver"),
                        json={"is_active": True}).status_code == 403
