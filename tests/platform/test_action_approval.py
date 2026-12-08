"""Action-level approval through the core ApprovalGate (memory broker, real browser)."""

import asyncio
import json
import threading
import time

import pytest
from sqlalchemy import select

import browser_agent.runner as runner_module
from browser_agent import models
from browser_agent.execution.approval import BrokerApprovalGate, MemoryApprovalBroker
from browser_agent.execution.steps import StepTracker
from browser_guard import ActionRequest, Decision, Redactor
from browser_agent.execution.control import ControlUnavailable
from browser_agent.planner import CALLER_PLANNER_METADATA
from tests.platform.runner_helpers import audit_actions, default_settings, goto, load, run

APPROVER = "ap@example.com"


def _caller(plan):
    return {"plan": plan, "planner": dict(CALLER_PLANNER_METADATA)}


class RecordingBroker(MemoryApprovalBroker):
    def __init__(self):
        super().__init__()
        self.put_calls = []

    def put_pending(self, task_id, record, ttl_seconds):
        self.put_calls.append((task_id, dict(record), ttl_seconds))
        super().put_pending(task_id, record, ttl_seconds)


@pytest.fixture
def broker(monkeypatch):
    b = RecordingBroker()
    monkeypatch.setattr(runner_module, "get_approval_broker", lambda settings=None: b)
    return b


class Decider(threading.Thread):
    """Polls the broker for the task's pending record and answers it once."""

    def __init__(self, broker, task_id, outcome):
        super().__init__(daemon=True)
        self.broker, self.task_id, self.outcome = broker, str(task_id), outcome
        self.records = []
        self.decided = None

    def run(self):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            record = self.broker.get_pending(self.task_id)
            if record:
                self.records.append(record)
                self.decided = self.broker.decide(self.task_id, record["request_id"], self.outcome)
                return
            time.sleep(0.05)


def _run_with(db, task_id, site, broker, outcome, **kw):
    decider = Decider(broker, task_id, outcome)
    decider.start()
    run(db, task_id, site, **kw)
    decider.join(timeout=5)
    return decider


def _approve():
    return {"approved": True, "approver": APPROVER, "reason": "ok"}


def _audit_payloads(db, task_id):
    with db() as s:
        rows = s.execute(select(models.AuditLog).where(models.AuditLog.entity_id == str(task_id))).scalars()
        return [(r.action, json.dumps(r.payload)) for r in rows]


def test_flagged_step_waits_and_continues_when_approved(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True},
            {"action": "screenshot"}]
    task_id = seed_task(db, metadata=_caller(plan))
    decider = _run_with(db, task_id, site, broker, _approve())
    task, steps = load(db, task_id)
    assert decider.decided is True
    assert task.status == "completed", task.metadata_.get("error")
    assert steps[1].output_data["approval"] == {"status": "approved", "approver": APPROVER, "reason": "ok"}
    actions = audit_actions(db, task_id)
    assert "guard.approval.requested" in actions and "guard.approval.resolved" in actions
    assert decider.records[0]["step_no"] == 2 and decider.records[0]["rule_id"] == "plan_step"


def test_denied_step_fails_the_task_without_dlq(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True},
            {"action": "screenshot"}]
    task_id = seed_task(db, metadata=_caller(plan))
    _run_with(db, task_id, site, broker, {"approved": False, "approver": APPROVER, "reason": "not today"})
    task, steps = load(db, task_id)
    assert task.status == "failed"
    error = task.metadata_["error"]
    assert error["type"] == "ApprovalDenied" and error["step_no"] == 2 and error["message"] == "not today"
    assert [s.status for s in steps] == ["completed", "failed", "created"]
    assert steps[1].error_message == "not today" and steps[1].completed_at is not None
    assert steps[1].output_data["approval"]["status"] == "denied"
    assert "dlq" not in (task.metadata_.get("reliability") or {})


def test_timeout_fails_the_task(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    run(db, task_id, site, settings=default_settings(action_approval_timeout_seconds=1))
    task, steps = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "ApprovalTimeout"
    assert steps[1].status == "failed" and steps[1].output_data["approval"]["status"] == "timed_out"


def test_unflagged_plan_never_reaches_the_gate(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice"}]
    task_id = seed_task(db, metadata=_caller(plan))
    run(db, task_id, site)
    task, _ = load(db, task_id)
    assert task.status == "completed" and broker.put_calls == []
    assert "guard.approval.requested" not in audit_actions(db, task_id)


def test_healed_target_needs_approval_when_configured(db, seed_task, site, broker):
    plan = [goto(site, "/healed.html"),
            {"action": "click", "target": "#btn-continue-old", "instruction": "click continue"}]
    task_id = seed_task(db, metadata=_caller(plan))
    decider = _run_with(db, task_id, site, broker, _approve(),
                        settings=default_settings(self_healing_on_heal="require_approval"))
    task, _ = load(db, task_id)
    assert task.status == "completed", task.metadata_.get("error")
    record = decider.records[0]
    assert record["original_target"] == "#btn-continue-old" and record["target"] == "#btn-continue-v2"
    assert record["strategy"] and record["rule_id"] == "on_heal"


def test_pending_record_hides_secret_value(db, seed_task, site, broker):
    secret = "hunter2-very-secret"
    plan = [goto(site), {"action": "fill", "target": "#user", "value": secret, "secret": True,
                         "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    decider = _run_with(db, task_id, site, broker, _approve())
    record = decider.records[0]
    assert record["value"] == "[SECRET]" and secret not in json.dumps(record)
    assert record["value_length"] == len(secret)
    assert secret not in json.dumps(broker.put_calls)
    payloads = _audit_payloads(db, task_id)
    assert any(action == "guard.action.requested" for action, _ in payloads)
    leaking = [action for action, payload in payloads if secret in payload]
    assert leaking == []


def test_pending_record_redacts_bearer_token(db, seed_task, site, broker):
    token = "abcdefghijklmnopqrstuvwxyz012345"
    plan = [goto(site), {"action": "fill", "target": "#user", "value": f"Bearer {token}", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    decider = _run_with(db, task_id, site, broker, _approve())
    record = decider.records[0]
    assert token not in json.dumps(record) and "[REDACTED_TOKEN]" in record["value"]


def test_abort_during_wait_ends_aborted(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True},
            {"action": "screenshot"}]
    task_id = seed_task(db, metadata=_caller(plan))
    # The outcome POST /abort writes: "aborted": True is the reserved marker.
    _run_with(db, task_id, site, broker,
              {"approved": False, "approver": "op@example.com", "reason": "aborted", "aborted": True})
    task, steps = load(db, task_id)
    assert task.status == "aborted" and task.metadata_["abort_reason"].startswith("Aborted by")
    assert "task.aborted" in audit_actions(db, task_id) and steps[2].status == "created"


def test_approver_reason_aborted_still_fails_the_task(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    # What the decision route writes: it never sets the "aborted" marker, whatever the reason.
    _run_with(db, task_id, site, broker, {"approved": False, "approver": APPROVER, "reason": "aborted"})
    task, _ = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "ApprovalDenied"


def test_second_decision_is_refused():
    broker = MemoryApprovalBroker()
    broker.put_pending("t1", {"request_id": "r1"}, 60)
    assert broker.decide("t1", "r1", {"approved": True, "approver": "a", "reason": ""}) is True
    assert broker.decide("t1", "r1", {"approved": False, "approver": "b", "reason": "no"}) is False
    outcome = asyncio.run(broker.wait_decision("t1", "r1", 0))
    assert outcome["approver"] == "a" and asyncio.run(broker.wait_decision("t1", "r1", 0)) is None


def test_decision_after_the_gate_timed_out_is_refused():
    broker = MemoryApprovalBroker()
    gate = BrokerApprovalGate(broker, task_id="t1", redactor=Redactor(), tracker=StepTracker(), live_hub=None,
                              timeout_seconds=0.3)
    request = ActionRequest(kind="click", target="#go")
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(gate.request(request, Decision("require_approval", reason="r"), None))
    assert broker.get_pending("t1") is None
    broker.put_pending("t1", {"request_id": request.id}, 60)  # even a record still in place: closed
    assert broker.decide("t1", request.id, {"approved": True, "approver": "a", "reason": ""}) is False


class LateDecisionBroker(MemoryApprovalBroker):
    """The first wait ends empty-handed while a decision lands just before the gate closes the request."""

    def __init__(self):
        super().__init__()
        self.waits = 0

    async def wait_decision(self, task_id, request_id, timeout):
        self.waits += 1
        if self.waits == 1:
            assert self.decide(task_id, request_id, {"approved": True, "approver": "late", "reason": ""})
            return None
        return await super().wait_decision(task_id, request_id, timeout)


def test_decision_that_won_the_race_with_the_timeout_is_honoured():
    broker = LateDecisionBroker()
    gate = BrokerApprovalGate(broker, task_id="t1", redactor=Redactor(), tracker=StepTracker(), live_hub=None,
                              timeout_seconds=1)
    outcome = asyncio.run(gate.request(ActionRequest(kind="click", target="#go"),
                                       Decision("require_approval", reason="r"), None))
    assert outcome.approved is True and outcome.approver == "late"


def test_decision_for_old_request_id_is_rejected():  # Review Focus 2
    broker = MemoryApprovalBroker()
    broker.put_pending("t1", {"request_id": "current"}, 60)
    assert broker.decide("t1", "stale-id", {"approved": True, "approver": "a", "reason": ""}) is False
    broker.clear_pending("t1", "current")
    assert broker.decide("t1", "stale-id", {"approved": True, "approver": "a", "reason": ""}) is False
    assert broker.decide("t1", "current", {"approved": True, "approver": "a", "reason": ""}) is False


def test_clear_pending_only_removes_its_own_request():  # final review 1(b)
    broker = MemoryApprovalBroker()
    broker.put_pending("t1", {"request_id": "new"}, 60)
    broker.clear_pending("t1", "old")
    assert broker.get_pending("t1") == {"request_id": "new"}
    broker.clear_pending("t1", "new")
    assert broker.get_pending("t1") is None


class ReplacedWhileWaitingBroker(MemoryApprovalBroker):
    """A new run (after the reaper requeued the task) writes its record while the old gate still waits."""

    async def wait_decision(self, task_id, request_id, timeout):
        if timeout:
            self.put_pending(task_id, {"request_id": "new-run"}, 60)
        return None


def test_old_gate_timeout_keeps_the_new_runs_record():  # final review 1(b)
    broker = ReplacedWhileWaitingBroker()
    gate = BrokerApprovalGate(broker, task_id="t1", redactor=Redactor(), tracker=StepTracker(), live_hub=None,
                              timeout_seconds=1)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(gate.request(ActionRequest(kind="click", target="#go"),
                                 Decision("require_approval", reason="r"), None))
    assert broker.get_pending("t1") == {"request_id": "new-run"}


def test_pending_record_is_cleared_after_the_decision_and_after_timeout(db, seed_task, site, broker):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    approved_id = seed_task(db, metadata=_caller(plan))
    _run_with(db, approved_id, site, broker, _approve())
    assert broker.get_pending(str(approved_id)) is None
    timed_out_id = seed_task(db, metadata=_caller(plan))
    run(db, timed_out_id, site, settings=default_settings(action_approval_timeout_seconds=1))
    assert broker.put_calls[-1][0] == str(timed_out_id)
    assert broker.get_pending(str(timed_out_id)) is None


class BrokenHub:
    tracker = None

    def publish_event(self, task_id, payload):
        raise ControlUnavailable("hub down")


def test_gate_survives_live_hub_failure(db, seed_task, site, broker, monkeypatch):
    monkeypatch.setattr(runner_module, "get_live_hub", lambda settings=None: BrokenHub())
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    _run_with(db, task_id, site, broker, _approve())
    task, _ = load(db, task_id)
    assert task.status == "completed", task.metadata_.get("error")


class FailingWaitBroker(MemoryApprovalBroker):
    async def wait_decision(self, task_id, request_id, timeout):
        raise ControlUnavailable("redis down")


def test_broker_failure_during_wait_fails_the_task_within_timeout(db, seed_task, site, monkeypatch):  # Review Focus 5
    failing = FailingWaitBroker()
    monkeypatch.setattr(runner_module, "get_approval_broker", lambda settings=None: failing)
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    timeout = 20
    started = time.monotonic()
    run(db, task_id, site, settings=default_settings(action_approval_timeout_seconds=timeout))
    elapsed = time.monotonic() - started
    task, _ = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "ApprovalDenied"
    assert "ControlUnavailable" in task.metadata_["error"]["message"]
    assert elapsed < timeout + 5
    assert failing.get_pending(str(task_id)) is None


class BlockingClearBroker(MemoryApprovalBroker):
    def clear_pending(self, task_id, request_id):
        time.sleep(10)  # a stalled Redis
        super().clear_pending(task_id, request_id)


def test_blocking_clear_pending_does_not_hold_the_task(db, seed_task, site, monkeypatch):  # Review Focus 5
    blocking = BlockingClearBroker()
    monkeypatch.setattr(runner_module, "get_approval_broker", lambda settings=None: blocking)
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice", "require_approval": True}]
    task_id = seed_task(db, metadata=_caller(plan))
    timeout = 3
    started = time.monotonic()
    run(db, task_id, site, settings=default_settings(action_approval_timeout_seconds=timeout))
    elapsed = time.monotonic() - started
    task, _ = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == "ApprovalTimeout"
    assert elapsed < timeout + 8, elapsed  # the 10 s clear would push it past
