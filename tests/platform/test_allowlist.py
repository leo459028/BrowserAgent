import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
import browser_agent.policy as policy
from browser_agent.config import get_settings
from browser_agent.policy import evaluate_task_policy
from tests.platform.runner_helpers import goto, load, run, use_plan


def _with_allowlist(monkeypatch, value, *modules):
    settings = get_settings().model_copy(update={"allowlist_domains": value})
    for module in modules or (policy,):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    return settings


def _decide(domains):
    return evaluate_task_policy({"risk_level": "low", "metadata": {"domains": domains}, "instructions": "look"})


def test_subdomain_of_a_listed_domain_is_allowed(monkeypatch):
    _with_allowlist(monkeypatch, "example.com")
    assert _decide(["app.example.com"]).allowed is True
    assert _decide(["example.com.evil.test"]).reason == "domain not allowlisted"


def test_star_allows_any_domain(monkeypatch):
    _with_allowlist(monkeypatch, "*")
    assert _decide(["anything.test", "example.org"]).allowed is True


def test_empty_allowlist_blocks_every_domain(monkeypatch):
    _with_allowlist(monkeypatch, "")
    decision = _decide(["example.com"])
    assert decision.allowed is False and decision.reason == "domain not allowlisted"


class _Session:
    def execute(self, stmt):
        return None


@pytest.fixture
def client():
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: _Session()
    return TestClient(app)


def test_readyz_reports_an_empty_allowlist(monkeypatch, client):
    _with_allowlist(monkeypatch, "", api)
    body = client.get("/readyz").json()
    assert body["checks"]["allowlist"] == {"ready": False, "domains_count": 0, "allow_all": False}
    assert body["status"] == "degraded" and any("ALLOWLIST_DOMAINS" in w for w in body["warnings"])


def test_readyz_allowlist_ready_with_domains(monkeypatch, client):
    _with_allowlist(monkeypatch, "example.com,example.org", api)
    body = client.get("/readyz").json()
    assert body["checks"]["allowlist"] == {"ready": True, "domains_count": 2, "allow_all": False}
    assert body["status"] == "ready" and body["warnings"] == []
    _with_allowlist(monkeypatch, "*", api)
    assert client.get("/readyz").json()["checks"]["allowlist"]["allow_all"] is True


def test_task_with_empty_allowlist_fails_at_its_first_goto(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site, allowed_domains=set())
    task, steps = load(db, task_id)
    assert task.status == "failed" and steps[0].status == "failed"
    assert task.metadata_["error"]["type"] == "NavigationBlocked"
