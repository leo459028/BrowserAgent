from urllib.parse import urlparse

import pytest

from browser_guard.artifacts import LocalArtifactStore
from browser_guard.events import InMemoryEventSink
from browser_guard.session import GovernedSession, SessionConfig
from tests.core.conftest import assert_never_reached_blocked_host, close, events, types_of


async def test_body_exception_still_ends_session_and_propagates(site, tmp_path):  # Review Focus 2
    sink = InMemoryEventSink()
    with pytest.raises(ZeroDivisionError):
        async with GovernedSession.open(SessionConfig(allow_domains=site.allow_domains, event_sink=sink)) as gs:
            await gs.goto(site.allowed + "/index.html")
            1 / 0
    assert sink.events[-1].type == "session.ended" and sink.events[-1].payload["status"] == "error"


async def test_raw_page_is_flagged_once_and_guards_still_apply(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    page = gs.raw_page()
    gs.raw_page()
    before = site.blocked_hits()
    await page.click("#out")
    await page.wait_for_timeout(500)
    assert types_of(gs).count("raw.accessed") == 1 and gs.state.action_level_governed is False
    assert "navigation.blocked" in types_of(gs)
    await assert_never_reached_blocked_host(page, site, before)
    assert urlparse(page.url).hostname == "localhost"


async def test_screenshot_video_and_trace_artifacts(make_session, site):
    gs = await make_session(record_video=True, record_trace=True)
    await gs.goto(site.allowed + "/index.html")
    shot = (await gs.screenshot()).artifact
    assert shot.content_type == "image/png" and (await gs.config.artifact_store.read(shot.uri))[:4] == b"\x89PNG"
    await close(gs)
    written = {e.payload["artifact_type"]: e.payload for e in events(gs) if e.type == "artifact.written"}
    assert written["trace"]["unredacted"] is True and written["video"]["content_type"] == "video/webm"
    assert written["screenshot"]["unredacted"] is False
    assert events(gs)[-1].type == "session.ended"


async def test_trace_and_video_off_by_default(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await close(gs)
    assert not [e for e in events(gs) if e.type == "artifact.written"]


async def test_local_artifact_store_rejects_paths_outside_base(tmp_path):
    with pytest.raises(ValueError):
        await LocalArtifactStore(tmp_path / "a").read(str(tmp_path / "b" / "x"))


def test_allow_domains_must_be_a_list_not_a_string():
    with pytest.raises(TypeError):
        SessionConfig(allow_domains="localhost")

async def test_events_after_raw_access_carry_action_level_governed_false(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    gs.raw_page()
    await gs.click("#go")
    evs = events(gs)
    start = next(i for i, e in enumerate(evs) if e.type == "raw.accessed")
    assert all("action_level_governed" not in e.payload for e in evs[:start])
    assert all(e.payload.get("action_level_governed") is False for e in evs[start:])
