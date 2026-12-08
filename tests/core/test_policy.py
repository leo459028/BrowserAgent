import re

import pytest

from browser_guard import ActionRequest, Decision, SessionState
from browser_guard.approval import CallbackApprovalGate, DenyApprovalGate
from browser_guard.policy import Rule, RulePolicy, host_allowed


@pytest.mark.parametrize(
    "host,domains,ok",
    [
        ("example.com", [], False),
        ("example.com", ["*"], True),
        ("example.com", ["example.com"], True),
        ("a.Example.com", ["example.com"], True),
        ("badexample.com", ["example.com"], False),
        ("example.com.evil.io", ["example.com"], False),
    ],
)
def test_host_allowed(host, domains, ok):
    assert host_allowed(host, domains) is ok


async def test_strictest_matching_rule_wins():
    p = RulePolicy(
        [
            Rule("a", "allow", kind="click"),
            Rule("b", "require_approval", kind="click", text_matches=r"(?i)submit"),
            Rule("c", "deny", kind="click", target_matches=r"#danger"),
        ]
    )
    st = SessionState("s", "http://x", 0, 0.0, True)
    click = lambda **kw: ActionRequest(kind="click", **kw)  # noqa: E731
    assert (await p.evaluate(click(target="#ok", context={"target_text": "Next"}), st)).verdict == "allow"
    d = await p.evaluate(click(target="#b", context={"target_text": "Submit order"}), st)
    assert (d.verdict, d.rule_id) == ("require_approval", "b")
    assert (await p.evaluate(click(target="#danger", context={"target_text": "Submit"}), st)).rule_id == "c"


async def test_default_and_needs_target_text():
    assert RulePolicy().needs_target_text is False
    assert RulePolicy([Rule("b", "allow", text_matches="x")]).needs_target_text is True
    decision = await RulePolicy(default="deny").evaluate(ActionRequest(kind="click"), SessionState("s", "", 0, 0.0, True))
    assert decision.verdict == "deny"


def test_bad_regex_fails_at_construction():
    with pytest.raises(re.error):
        Rule("x", "deny", target_matches="(")


async def test_deny_gate_denies_and_callback_gate_wraps_bool():
    st = SessionState("s", "", 0, 0.0, True)
    req = ActionRequest(kind="click")
    d = Decision("require_approval")
    assert (await DenyApprovalGate().request(req, d, st)).approved is False

    async def yes(r, dd, s):
        return True

    assert (await CallbackApprovalGate(yes).request(req, d, st)).approved is True
