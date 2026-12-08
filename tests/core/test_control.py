import pytest

from browser_guard import ControlCommand, SessionAborted
from browser_guard.control import InProcessControlChannel
from tests.core.conftest import assert_never_reached_blocked_host, close, events, types_of


async def test_abort_stops_next_action_and_ends_session_aborted(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    await ch.send(gs.session_id, ControlCommand("abort", {"reason": "operator"}, operator="ops@example.com"))
    with pytest.raises(SessionAborted):
        await gs.click("#go")
    with pytest.raises(SessionAborted):
        await gs.click("#go")
    await close(gs)
    assert events(gs)[-1].payload["status"] == "aborted"
    aborted = [e for e in events(gs) if e.type == "control.aborted"]
    assert aborted[0].payload == {"reason": "operator", "operator": "ops@example.com"}


@pytest.mark.all_engines
async def test_pause_human_actions_resume(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    box = await gs.raw_page().locator("#user").bounding_box()

    def send(t, p=None):
        return ch.send(gs.session_id, ControlCommand(t, p or {}, operator="ops"))

    await send("pause", {"reason": "captcha"})
    await send("human_action", {"action": "click", "x": box["x"] + 5, "y": box["y"] + 5})
    await send("human_action", {"action": "type", "text": "otp-918273"})
    await send("resume")
    await gs.click("#go")
    assert await gs.raw_page().locator("#user").input_value() == "otp-918273"
    human = [e for e in events(gs) if e.type == "human.action"]
    assert human[0].payload["element"]["id"] == "user" and human[1].payload["text_length"] == 10
    assert "otp-918273" not in "".join(e.to_json() for e in events(gs))
    order = [t for t in types_of(gs) if t.startswith("control.")]
    assert order == ["control.paused", "control.resumed"]


async def test_human_click_cannot_leave_the_allowlist(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    box = await gs.raw_page().locator("#out").bounding_box()
    before = site.blocked_hits()
    for command in [
        ControlCommand("pause", operator="ops"),
        ControlCommand("human_action", {"action": "click", "x": box["x"] + box["width"] / 2,
                                        "y": box["y"] + box["height"] / 2}, operator="ops"),
        ControlCommand("resume", operator="ops"),
    ]:
        await ch.send(gs.session_id, command)
    await gs.checkpoint()
    await gs.raw_page().wait_for_timeout(500)
    assert "navigation.blocked" in types_of(gs)
    await assert_never_reached_blocked_host(gs.raw_page(), site, before)


async def test_pause_timeout_aborts(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch, pause_timeout_seconds=0.5)
    await gs.goto(site.allowed + "/index.html")
    await ch.send(gs.session_id, ControlCommand("pause"))
    with pytest.raises(SessionAborted) as exc:
        await gs.click("#go")
    assert exc.value.reason == "pause_timeout"


async def test_human_action_outside_pause_is_ignored(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    await gs.raw_page().locator("#user").focus()
    await ch.send(gs.session_id, ControlCommand("human_action", {"action": "type", "text": "sneaky"}))
    await gs.click("#go")
    assert "human.action" not in types_of(gs)
    assert await gs.raw_page().locator("#user").input_value() == ""


async def test_unsupported_human_action_is_recorded_and_does_nothing(make_session, site):
    ch = InProcessControlChannel()
    gs = await make_session(control=ch)
    await gs.goto(site.allowed + "/index.html")
    for command in [ControlCommand("pause"), ControlCommand("human_action", {"action": "drag"}), ControlCommand("resume")]:
        await ch.send(gs.session_id, command)
    await gs.checkpoint()
    human = [e for e in events(gs) if e.type == "human.action"]
    assert human[0].payload["error"] == "unsupported action"


async def test_frames_published_after_actions_and_sink_errors_ignored(make_session, site):
    class Sink:
        frames = []

        async def publish(self, session_id, jpeg, meta):
            self.frames.append((jpeg[:3], meta))
            raise OSError("x")

    s = Sink()
    gs = await make_session(frame_sink=s)
    await gs.goto(site.allowed + "/index.html")
    await gs.click("#go")
    assert len(s.frames) == 2 and s.frames[0][0] == b"\xff\xd8\xff" and s.frames[0][1]["paused"] is False


class RecordingFrameSink:
    def __init__(self):
        self.items = []

    async def publish(self, session_id, jpeg, meta):
        self.items.append((jpeg, meta))


async def test_paused_session_publishes_frames_periodically(make_session, site):
    import asyncio

    frames, channel = RecordingFrameSink(), InProcessControlChannel()
    gs = await make_session(control=channel, frame_sink=frames, paused_frame_interval_seconds=0.2)
    await gs.goto(site.allowed + "/index.html")
    before = len(frames.items)
    await channel.send(gs.session_id, ControlCommand("pause"))
    task = asyncio.ensure_future(gs.checkpoint())
    await asyncio.sleep(1.0)
    await channel.send(gs.session_id, ControlCommand("resume"))
    await task
    paused = [m for _, m in frames.items[before:] if m["paused"]]
    assert 2 <= len(paused) <= 6


async def test_paused_frame_interval_zero_disables_periodic_frames(make_session, site):
    import asyncio

    frames, channel = RecordingFrameSink(), InProcessControlChannel()
    gs = await make_session(control=channel, frame_sink=frames, paused_frame_interval_seconds=0)
    await gs.goto(site.allowed + "/index.html")
    before = len(frames.items)
    await channel.send(gs.session_id, ControlCommand("pause"))
    task = asyncio.ensure_future(gs.checkpoint())
    await asyncio.sleep(0.6)
    await channel.send(gs.session_id, ControlCommand("resume"))
    await task
    assert [m for _, m in frames.items[before:] if m["paused"]] == []
