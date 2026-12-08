import asyncio

import pytest

from browser_guard import (
    ActionFailed,
    ActionRequest,
    ApprovalDenied,
    ApprovalOutcome,
    ApprovalTimeout,
    AuditUnavailable,
    BudgetExceeded,
    GuardError,
    NavigationBlocked,
    PolicyDenied,
)
from browser_guard.approval import CallbackApprovalGate
from browser_guard.events import InMemoryEventSink
from browser_guard.policy import Rule, RulePolicy
from tests.core.conftest import events, types_of


@pytest.mark.all_engines
async def test_actions_record_live_events_with_real_durations(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await gs.fill("#user", "alice")
    await gs.select("#color", "green")
    await gs.click("#next")
    assert types_of(gs)[:4] == ["session.started", "action.requested", "action.decided", "action.completed"]
    done = [e for e in events(gs) if e.type == "action.completed"]
    assert len(done) == 4 and len({e.payload["duration_ms"] for e in done}) > 1
    assert gs.state.action_count == 4


async def test_secret_fill_never_appears_in_events_or_html_artifact(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await gs.fill("#pass", "hunter2-s3cret", secret=True)
    art = await gs.capture_html()
    dump = "".join(e.to_json() for e in events(gs)) + (await gs.config.artifact_store.read(art.uri)).decode()
    assert "hunter2-s3cret" not in dump and "abcdefghijklmnop12345" not in dump


async def test_secret_in_playwright_error_is_scrubbed(make_session, site):  # Review Focus 3
    gs = await make_session(action_timeout_seconds=1)
    await gs.goto(site.allowed + "/index.html")
    with pytest.raises(ActionFailed) as exc:
        await gs.fill("#missing", "hunter2-s3cret", secret=True)
    failed = [e for e in events(gs) if e.type == "action.failed"][0]
    assert "hunter2-s3cret" not in str(exc.value) and "hunter2-s3cret" not in failed.to_json()


async def test_goto_outside_allowlist_and_bad_schemes_are_blocked(make_session, site):  # Review Focus 4
    gs = await make_session()
    for url in [site.blocked + "/index.html", "file:///etc/passwd", "data:text/html,<p>x", "javascript:alert(1)"]:
        with pytest.raises(NavigationBlocked):
            await gs.goto(url)
    assert types_of(gs).count("navigation.blocked") == 4 and gs.state.action_count == 0


async def test_empty_allowlist_blocks_everything_and_star_allows(make_session, site):
    with pytest.raises(NavigationBlocked):
        await (await make_session(allow_domains=[])).goto(site.allowed + "/index.html")
    await (await make_session(allow_domains=["*"])).goto(site.blocked + "/index.html")


async def test_policy_deny_and_policy_error_both_stop_the_action(make_session, site):
    gs = await make_session(policy=RulePolicy([Rule("no-go", "deny", kind="click", target_matches="#go")]))
    await gs.goto(site.allowed + "/index.html")
    with pytest.raises(PolicyDenied):
        await gs.click("#go")

    class Boom:
        async def evaluate(self, r, s):
            raise RuntimeError("x")

    with pytest.raises(PolicyDenied):
        await (await make_session(policy=Boom())).goto(site.allowed + "/index.html")


async def test_text_rule_requires_approval_and_default_gate_denies(make_session, site):
    rule = Rule("submit", "require_approval", kind="click", text_matches=r"(?i)submit")
    gs = await make_session(policy=RulePolicy([rule]))
    await gs.goto(site.allowed + "/index.html")
    await gs.click("#go")
    with pytest.raises(ApprovalDenied):
        await gs.click("#submit")
    assert "approval.requested" in types_of(gs)


async def test_approval_granted_and_timeout(make_session, site):
    rule = Rule("submit", "require_approval", kind="click", text_matches=r"(?i)submit")

    async def yes(r, d, s):
        return ApprovalOutcome(True, approver="bob")

    gs = await make_session(policy=RulePolicy([rule]), approval_gate=CallbackApprovalGate(yes))
    await gs.goto(site.allowed + "/index.html")
    await gs.click("#submit")

    async def never(r, d, s):
        await asyncio.sleep(60)

    gs2 = await make_session(
        policy=RulePolicy([rule]), approval_gate=CallbackApprovalGate(never), approval_timeout_seconds=0.3
    )
    await gs2.goto(site.allowed + "/index.html")
    with pytest.raises(ApprovalTimeout):
        await gs2.click("#submit")


async def test_budget_stops_the_session(make_session, site):
    gs = await make_session(max_actions=1)
    await gs.goto(site.allowed + "/index.html")
    with pytest.raises(BudgetExceeded):
        await gs.click("#go")
    with pytest.raises(BudgetExceeded):
        await gs.click("#go")


async def test_audit_sink_failure_blocks_the_action(make_session, site):
    class Flaky(InMemoryEventSink):
        broken = False

        async def emit(self, event):
            if self.broken:
                raise OSError("down")
            await super().emit(event)

    sink = Flaky()
    gs = await make_session(event_sink=sink)
    await gs.goto(site.allowed + "/index.html")
    sink.broken = True
    with pytest.raises(AuditUnavailable):
        await gs.fill("#user", "x")
    sink.broken = False
    assert await gs.raw_page().locator("#user").input_value() == ""


async def test_concurrent_acts_are_serialised(make_session, site):  # Review Focus 5
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await asyncio.gather(gs.fill("#user", "a"), gs.select("#color", "red"), gs.click("#go"))
    evs = events(gs)
    assert [e.seq for e in evs] == list(range(1, len(evs) + 1))
    ids = [e.payload.get("request_id") or e.payload["request"]["id"] for e in evs if e.type.startswith("action.")]
    assert ids == sorted(ids, key=ids.index) and all(
        ids[i] == ids[i + 1] == ids[i + 2] for i in range(0, len(ids), 3)
    )


async def test_custom_action_kind_goes_through_the_gate(make_session, site):
    gs = await make_session(policy=RulePolicy([Rule("no-hover", "deny", kind="hover")]))

    async def hover(page, req):
        await page.hover(req.target)

    gs.register_action("hover", hover)
    await gs.goto(site.allowed + "/index.html")
    with pytest.raises(PolicyDenied):
        await gs.act(ActionRequest(kind="hover", target="#go"))
    with pytest.raises(GuardError):
        await gs.act(ActionRequest(kind="unknown-kind"))


async def test_goto_that_redirects_off_the_allowlist_raises_navigation_blocked(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    before = site.blocked_hits()
    with pytest.raises(NavigationBlocked):
        await gs.goto(site.allowed + "/redirect-out")
    assert site.blocked_hits() == before and "navigation.blocked" in types_of(gs)

async def test_blocked_third_party_iframe_does_not_fail_goto(make_session, site):
    gs = await make_session()
    result = await gs.goto(site.allowed + "/framed.html")
    blocked = [e for e in events(gs) if e.type == "navigation.blocked"]
    assert result.kind == "goto" and gs.state.action_count == 1 and "action.failed" not in types_of(gs)
    assert blocked and blocked[0].payload["main_frame"] is False


@pytest.mark.all_engines
async def test_goto_follows_an_allowed_redirect(make_session, site, engine):
    gs = await make_session(action_timeout_seconds=10)
    await gs.goto(site.allowed + "/redirect-in")
    assert await gs.raw_page().get_by_role("heading", name="Page Two").count() == 1
    expected = "/redirect-in" if engine == "webkit" else "/page2.html"  # see test_guards
    assert gs.state.url.endswith(expected) and "navigation.blocked" not in types_of(gs)


async def test_malformed_goto_url_is_navigation_blocked(make_session):
    gs = await make_session()
    with pytest.raises(NavigationBlocked):
        await gs.goto("http://[bad/x")


async def test_wait_for_uses_its_own_shorter_timeout(make_session, site):
    import time

    gs = await make_session(action_timeout_seconds=30)
    await gs.goto(site.allowed + "/index.html")
    started = time.monotonic()
    with pytest.raises(ActionFailed):
        await gs.act(ActionRequest(kind="wait_for", target="#never", args={"timeout_ms": 300}))
    assert time.monotonic() - started < 3


async def test_wait_for_timeout_cannot_exceed_the_action_timeout(make_session, site):
    import time

    gs = await make_session(action_timeout_seconds=1)
    await gs.goto(site.allowed + "/index.html")
    started = time.monotonic()
    with pytest.raises(ActionFailed):
        await gs.act(ActionRequest(kind="wait_for", target="#never", args={"timeout_ms": 60000}))
    assert time.monotonic() - started < 5


async def test_short_human_text_does_not_corrupt_structural_event_fields(make_session, site):
    from browser_guard import ControlCommand
    from browser_guard.control import InProcessControlChannel

    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    for command in [ControlCommand("pause"), ControlCommand("human_action", {"action": "type", "text": "a"}),
                    ControlCommand("resume")]:
        await ch.send(gs.session_id, command)
    await gs.click("#go")
    requested = [e for e in events(gs) if e.type == "action.requested"][-1].payload["request"]
    decided = [e for e in events(gs) if e.type == "action.decided"][-1].payload
    assert (requested["source"], requested["kind"], decided["verdict"]) == ("api", "click", "allow")
    assert "[SECRET]" not in requested["url"]
