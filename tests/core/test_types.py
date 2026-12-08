import json

from browser_guard import SECRET_PLACEHOLDER, ActionRequest, Observation, SessionEvent


def test_recorded_request_hides_secret_args():
    req = ActionRequest(kind="fill", target="#pass", args={"value": "hunter2"}, secret_args=frozenset({"value"}))
    assert req.recorded()["args"] == {"value": SECRET_PLACEHOLDER}
    assert req.secret_values() == ["hunter2"]
    assert "hunter2" not in json.dumps(req.recorded())


def test_observation_is_always_untrusted():
    assert Observation(url="u", title="t", aria_snapshot="").untrusted is True


def test_event_serialises_to_one_json_line():
    line = SessionEvent("s", 1, 1.0, "session.started", {"a": 1}, {"attempt": "1"}).to_json()
    assert "\n" not in line and json.loads(line)["seq"] == 1

def test_spec_headline_imports_work():
    from browser_guard import (  # noqa: F401
        CallbackApprovalGate,
        GovernedSession,
        InMemoryEventSink,
        JsonlEventSink,
        LocalArtifactStore,
        LocalBrowserProvider,
        LocalKmsProvider,
        Redactor,
        Rule,
        RulePolicy,
        SessionConfig,
        SessionVault,
    )
