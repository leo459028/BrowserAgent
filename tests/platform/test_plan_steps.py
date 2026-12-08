import pytest

from browser_agent.execution.plan_steps import step_target, to_action_request
from browser_agent.execution.steps import StepTracker
from browser_agent.planner import CALLER_PLANNER_METADATA, PlanValidationError, validate_caller_plan


def test_each_plan_action_maps_to_a_core_kind():
    assert to_action_request({"action": "wait", "ms": 250}).kind == "wait_for"
    assert to_action_request({"action": "wait", "ms": 250}).args == {"ms": 250}
    assert to_action_request({"action": "wait", "ms": 250}).target is None
    assert to_action_request({"action": "press", "target": "#q", "value": "Enter"}).args == {"key": "Enter"}
    assert to_action_request({"action": "fill", "target": "#q", "value": "x"}).args == {"value": "x"}
    assert to_action_request({"action": "goto", "url": "https://example.com/a"}).target == "https://example.com/a"
    assert to_action_request({"action": "goto", "target": "https://example.com/b"}).target == "https://example.com/b"
    assert to_action_request({"action": "screenshot"}).args == {"full_page": True}
    assert to_action_request({"action": "extract_text", "target": "h1"}).kind == "extract_text"
    r = to_action_request({"action": "click", "target": "#go", "fallback_selectors": ["#go2"], "instruction": "Go"})
    assert r.kind == "click" and r.target == "#go"
    assert r.args == {"fallback_selectors": ["#go2"], "instruction": "Go"}
    assert step_target({"action": "goto", "url": "u"}) == "u" and step_target({"action": "screenshot"}) is None


def test_unknown_action_raises_value_error():
    with pytest.raises(ValueError):
        to_action_request({"action": "eval", "target": "x"})


def test_validate_caller_plan_reports_every_error():
    with pytest.raises(PlanValidationError) as exc:
        validate_caller_plan([{"action": "goto"}, {"action": "hack"}, "x"])
    assert [e["step_no"] for e in exc.value.errors] == [1, 2, 3]
    for bad in ([], None, {"steps": []}):
        with pytest.raises(PlanValidationError):
            validate_caller_plan(bad)


def test_validate_caller_plan_returns_steps_unchanged():
    plan = [{"action": "goto", "url": "https://example.com"}, {"action": "screenshot"}]
    assert validate_caller_plan(plan) == plan
    assert CALLER_PLANNER_METADATA["source"] == "caller" and CALLER_PLANNER_METADATA["fallback_used"] is False


def test_step_tracker_remembers_the_current_step():
    t = StepTracker()
    t.bind("r1", 1, "goto")
    t.bind("r2", 2, "click")
    assert t.step_for("r1") == (1, "goto") and t.step_for(None) is None and t.current == (2, "click")
