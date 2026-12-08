"""GET /v1/ops/dlp/status reports masked tasks read from the database, not in-process counters."""
import uuid

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from tests.platform.conftest import TENANT

OTHER_TENANT = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


def headers(role="operator"):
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


def add_task(db, tenant, masked):
    with db() as s:
        if s.get(models.Tenant, tenant) is None:
            s.add(models.Tenant(id=tenant, name=f"t-{tenant.hex[-4:]}"))
        tid = uuid.uuid4()
        s.add(models.Task(id=tid, tenant_id=tenant, title="t", instructions="i", status="completed",
                          risk_level="low", metadata_={}, browser_engine="chromium",
                          correlation_id=f"corr-{tid.hex[:8]}", dlp_masked=masked))
        s.commit()


def test_dlp_status_counts_masked_tasks_of_the_tenant(client, db):
    add_task(db, TENANT, True)
    add_task(db, TENANT, True)
    add_task(db, TENANT, False)
    add_task(db, OTHER_TENANT, True)
    res = client.get("/v1/ops/dlp/status", headers=headers())
    assert res.status_code == 200
    assert res.json()["masked_tasks_count"] == 2


def test_dlp_status_has_no_undriven_counters(client):
    body = client.get("/v1/ops/dlp/status", headers=headers()).json()
    assert "masked_elements_count" not in body and "redacted_strings_count" not in body
    assert {"enabled", "mask_passwords", "redact_tokens", "masked_tasks_count", "active_rules", "status"} <= set(body)
