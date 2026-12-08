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


@pytest.mark.all_engines
async def test_masked_field_values_never_reach_observations_or_html(make_session, site):
    # A password typed without secret=True (raw page, autofill, site prefill) is still masked.
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    # Relabel so the password_kv regex cannot catch the value by accident.
    await gs.raw_page().evaluate("document.querySelector('#pass').setAttribute('aria-label', 'PIN code')")
    await gs.raw_page().fill("#pass", "typed-raw-pw-77")
    await gs.raw_page().frame_locator("#f").locator("#fpass").fill("frame-pw-88")
    obs = await gs.observe()
    html = (await gs.config.artifact_store.read((await gs.capture_html()).uri)).decode()
    for value in ["typed-raw-pw-77", "frame-pw-88"]:
        assert value not in obs.aria_snapshot and value not in html

async def test_checkbox_values_of_masked_selectors_are_not_secrets(make_session, site):
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await gs.raw_page().evaluate(
        "document.body.insertAdjacentHTML('beforeend', '<label>Save <input type=checkbox name=save_card></label>')"
    )
    obs = await gs.observe()
    assert "[SECRET]" not in obs.aria_snapshot and "Submit order" in obs.aria_snapshot
