"""POST /v1/ops/tasks/recover-stuck runs one reaper sweep (operator, admin)."""
import uuid

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from tests.platform.conftest import TENANT


def headers(role):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000005"), tenant_id=TENANT,
                         email=f"{role}@example.com", roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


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


def test_creator_cannot_recover_stuck_tasks(client):
    assert client.post("/v1/ops/tasks/recover-stuck", headers=headers("creator")).status_code == 403


def test_operator_recovers_stuck_tasks(client):
    res = client.post("/v1/ops/tasks/recover-stuck", headers=headers("operator"))
    assert res.status_code == 200
    assert set(res.json()) == {"scanned", "requeued", "dead_lettered", "republished"}
