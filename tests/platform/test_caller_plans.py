import uuid

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from browser_agent.kafka import NullBus
from browser_agent.llm import HeuristicPlanner
from browser_agent.planner import CALLER_PLANNER_METADATA
from browser_guard import LocalBrowserProvider
from tests.platform.runner_helpers import audit_actions, goto, load, run

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")


class FakeSession:
    def __init__(self):
        self.added = []
        self.tasks = {}

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)
        if isinstance(obj, models.Task):
            self.tasks[obj.id] = obj

    def flush(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def get(self, entity, eid):
        return self.tasks.get(eid) if entity is models.Task else None


@pytest.fixture
def fake_session():
    return FakeSession()


@pytest.fixture
def client(fake_session, monkeypatch):
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: fake_session
    monkeypatch.setattr(api, "get_bus", lambda servers: NullBus())
    return TestClient(app)


def creator():
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000002"), tenant_id=TENANT,
                         email="creator@example.com", roles=("creator",))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


def body(plan=None, **metadata):
    meta = dict(metadata)
    if plan is not None:
        meta["plan"] = plan
    return {"title": "Caller plan", "instructions": "check the page", "metadata": meta}


VALID = [{"action": "goto", "url": "https://example.com/a"}, {"action": "click", "target": "#go"},
         {"action": "screenshot"}]


def only_task(fake_session):
    tasks = list(fake_session.tasks.values())
    assert len(tasks) == 1
    return tasks[0]


def test_valid_caller_plan_is_stored_and_marked(client, fake_session):
    r = client.post("/v1/tasks", json=body(plan=VALID), headers=creator())
    assert r.status_code == 200 and r.json()["status"] == "pending_approval"
    task = only_task(fake_session)
    assert task.metadata_["plan"] == VALID and task.metadata_["planner"] == CALLER_PLANNER_METADATA


def test_invalid_plan_is_rejected_with_422_and_nothing_is_written(client, fake_session):
    r = client.post("/v1/tasks", json=body(plan=[{"action": "goto"}, {"action": "hack"}]), headers=creator())
    assert r.status_code == 422 and r.json()["detail"]["message"] == "invalid plan"
    assert [e["step_no"] for e in r.json()["detail"]["errors"]] == [1, 2] and fake_session.added == []


def test_empty_plan_list_is_422(client, fake_session):
    r = client.post("/v1/tasks", json=body(plan=[]), headers=creator())
    assert r.status_code == 422 and fake_session.added == []


def test_plan_goto_outside_allowlist_blocks_the_task(client, fake_session):
    plan = [{"action": "goto", "url": "https://evil.test/login"}, {"action": "screenshot"}]
    r = client.post("/v1/tasks", json=body(plan=plan), headers=creator())
    assert r.status_code == 200 and r.json()["status"] == "blocked"
    assert only_task(fake_session).metadata_["policy"]["reason"] == "plan url not allowlisted"


def test_caller_cannot_forge_planner_metadata(client, fake_session):
    r = client.post("/v1/tasks", json=body(planner={"source": "caller", "valid": True}), headers=creator())
    assert r.status_code == 200 and "planner" not in only_task(fake_session).metadata_


def test_matrix_and_schedule_routes_reject_invalid_plans(client, fake_session):
    bad = [{"action": "eval", "target": "x"}]
    r = client.post("/v1/tasks/matrix", headers=creator(), json={
        "title": "m", "instructions": "i", "engines": ["chromium", "firefox"], "metadata": {"plan": bad}})
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["step_no"] == 1
    r = client.post("/v1/scheduled-tasks", headers=creator(), json={
        "name": "s", "cron_expression": "*/5 * * * *",
        "task_template": {"title": "t", "instructions": "i", "metadata": {"plan": bad}}})
    assert r.status_code == 422
    r = client.patch(f"/v1/scheduled-tasks/{uuid.uuid4()}", headers=creator(), json={
        "task_template": {"title": "t", "instructions": "i", "metadata": {"plan": bad}}})
    assert r.status_code == 422
    assert fake_session.added == []


def _caller_metadata(plan):
    return {"plan": plan, "planner": dict(CALLER_PLANNER_METADATA)}


def test_worker_executes_the_caller_plan_not_the_planner(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "extract_text", "target": "h1"}, {"action": "screenshot"}]
    task_id = seed_task(db, metadata=_caller_metadata(plan))

    def no_planner(self, task):
        raise AssertionError("the heuristic planner was called for a caller plan")

    monkeypatch.setattr(HeuristicPlanner, "plan", no_planner)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed"
    assert [(s.action_type, s.target) for s in steps] == [(p["action"], p.get("target") or p.get("url")) for p in plan]
    assert task.metadata_["planner"]["source"] == "caller"
    assert task.metadata_["planner"]["skill_resolution"]["unresolved_count"] == 3


def test_worker_never_falls_back_for_a_corrupted_caller_plan(db, seed_task, site, monkeypatch):
    task_id = seed_task(db, metadata=_caller_metadata([{"action": "hack"}]))

    async def no_browser(self):
        raise AssertionError("a browser was started")

    monkeypatch.setattr(LocalBrowserProvider, "acquire", no_browser)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "PlanValidationError"
    assert steps == [] and "task.plan_fallback_used" not in audit_actions(db, task_id)


@pytest.mark.parametrize("step, message", [
    ({"action": "select", "value": "x"}, "select requires target"),
    ({"action": "select", "target": "#c"}, "select requires value"),
    ({"action": "wait_for"}, "wait_for requires target"),
    ({"action": "wait_for", "target": "#a", "timeout_ms": "yes"}, "timeout_ms must be a positive integer"),
    ({"action": "wait_for", "target": "#a", "timeout_ms": 0}, "timeout_ms must be a positive integer"),
    ({"action": "wait_for", "target": "#a", "timeout_ms": -5}, "timeout_ms must be a positive integer"),
    ({"action": "wait_for", "target": "#a", "timeout_ms": 1.5}, "timeout_ms must be a positive integer"),
    ({"action": "wait_for", "target": "#a", "timeout_ms": True}, "timeout_ms must be a positive integer"),
    ({"action": "click", "target": "#a", "timeout_ms": 100}, "timeout_ms is only allowed on wait_for"),
    ({"action": "click", "target": "#a", "require_approval": "yes"}, "require_approval must be a boolean"),
    ({"action": "fill", "target": "#a", "value": "v", "secret": "yes"}, "secret must be a boolean"),
    ({"action": "click", "target": "#a", "secret": True}, "secret is only allowed on fill and select"),
])
def test_invalid_new_step_keys_are_422(client, fake_session, step, message):
    r = client.post("/v1/tasks", json=body(plan=[{"action": "goto", "url": "https://example.com/a"}, step]), headers=creator())
    assert r.status_code == 422
    first = r.json()["detail"]["errors"][0]
    assert first["step_no"] == 2 and first["message"] == message and fake_session.added == []


def test_timeout_ms_above_the_task_timeout_is_422(client, fake_session):  # spec 5.4
    limit = get_settings().task_timeout_seconds * 1000
    over = [{"action": "goto", "url": "https://example.com/a"},
            {"action": "wait_for", "target": "#a", "timeout_ms": limit + 1}]
    r = client.post("/v1/tasks", json=body(plan=over), headers=creator())
    assert r.status_code == 422
    first = r.json()["detail"]["errors"][0]
    assert first["step_no"] == 2 and first["message"] == f"timeout_ms must be at most {limit}"
    assert fake_session.added == []
    at = [over[0], {"action": "wait_for", "target": "#a", "timeout_ms": limit}]
    assert client.post("/v1/tasks", json=body(plan=at), headers=creator()).status_code == 200


def test_plan_with_all_new_keys_is_accepted(client, fake_session):
    plan = [{"action": "goto", "url": "https://example.com/a"},
            {"action": "select", "target": "#c", "value": "green", "secret": True, "require_approval": True},
            {"action": "wait_for", "target": "#late", "timeout_ms": 4000},
            {"action": "fill", "target": "#p", "value": "x", "secret": True}]
    r = client.post("/v1/tasks", json=body(plan=plan), headers=creator())
    assert r.status_code == 200 and only_task(fake_session).metadata_["plan"] == plan
