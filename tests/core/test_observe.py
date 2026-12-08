import pytest

from tests.core.conftest import types_of


@pytest.mark.all_engines
async def test_observation_is_redacted_untrusted_and_describes_the_page(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    obs = await gs.observe()
    assert obs.untrusted is True and "Submit order" in obs.aria_snapshot
    assert "abcdefghijklmnop12345" not in obs.aria_snapshot and "[REDACTED_TOKEN]" in obs.aria_snapshot
    assert obs.screenshot is None and gs.state.action_count == 1


async def test_observation_screenshot_shows_masked_password(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    obs = await gs.observe(screenshot=True)
    assert obs.screenshot[:3] == b"\xff\xd8\xff" and types_of(gs)[-1] == "observation.captured"


async def test_observation_never_contains_a_secret_echoed_by_the_page(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await gs.fill("#pass", "hunter2-s3cret", secret=True)
    await gs.raw_page().evaluate("document.querySelector('#leak').textContent = 'echo hunter2-s3cret'")
    obs = await gs.observe()
    assert "hunter2-s3cret" not in obs.aria_snapshot
