import pytest

from browser_guard import ActionFailed, ActionRequest, ApprovalDenied, PolicyDenied
from browser_guard.healing import HeuristicLocatorResolver
from browser_guard.policy import Rule, RulePolicy
from tests.core.conftest import events, types_of


async def test_missing_target_is_healed_and_recorded(make_session, site):
    gs = await make_session(resolver=HeuristicLocatorResolver(), action_timeout_seconds=5)
    await gs.goto(site.allowed + "/healed.html")
    res = await gs.act(ActionRequest(kind="click", target="#btn-continue-old", args={"instruction": "click continue"}))
    assert res.healed["target"] == "#btn-continue-v2" and res.healed["confidence"] >= 0.65
    assert "action.healed" in types_of(gs)
    healed = [e for e in events(gs) if e.type == "action.healed"][0].payload
    assert healed["original_target"] == "#btn-continue-old" and healed["strategy"] == "heuristic_feature_match"


async def test_healed_target_is_re_evaluated_by_policy(make_session, site):
    policy = RulePolicy([Rule("no-delete", "deny", kind="click", target_matches=r"#delete-account")])
    gs = await make_session(resolver=HeuristicLocatorResolver(), policy=policy, action_timeout_seconds=5)
    await gs.goto(site.allowed + "/healed.html")
    with pytest.raises(PolicyDenied):
        await gs.act(ActionRequest(kind="click", target="#delete-old", args={"instruction": "delete account"}))


async def test_on_heal_deny_and_require_approval(make_session, site):
    for mode, exc in [("deny", PolicyDenied), ("require_approval", ApprovalDenied)]:
        gs = await make_session(resolver=HeuristicLocatorResolver(), on_heal=mode, action_timeout_seconds=5)
        await gs.goto(site.allowed + "/healed.html")
        with pytest.raises(exc):
            await gs.act(ActionRequest(kind="click", target="#btn-continue-old", args={"instruction": "continue"}))


async def test_fallback_selectors_are_tried_first(make_session, site):
    gs = await make_session(resolver=HeuristicLocatorResolver(), action_timeout_seconds=5)
    await gs.goto(site.allowed + "/healed.html")
    res = await gs.act(ActionRequest(kind="click", target="#gone", args={"fallback_selectors": ["#nope", "#delete-account"]}))
    assert (res.healed["target"], res.healed["strategy"], res.healed["confidence"]) == ("#delete-account", "fallback_cascade", 1.0)


async def test_without_resolver_missing_target_fails(make_session, site):
    gs = await make_session(action_timeout_seconds=1)
    await gs.goto(site.allowed + "/healed.html")
    with pytest.raises(ActionFailed):
        await gs.click("#btn-continue-old")
