from urllib.parse import urlparse

import pytest

from tests.core.conftest import assert_never_reached_blocked_host
from browser_guard.browser import LocalBrowserProvider, RemoteBrowserProvider
from browser_guard.guards import CONTEXT_DEFAULTS, install_dlp_mask, install_network_guard, navigation_allowed


@pytest.fixture
async def provider(engine):
    """An acquired browser of the parametrised engine, released at teardown."""
    p = LocalBrowserProvider(engine)
    browser = await p.acquire()
    yield browser
    await p.release(browser)


@pytest.fixture
def blocked():
    return []


async def _guarded_context(browser, site, blocked, subresources="any"):
    ctx = await browser.new_context(**CONTEXT_DEFAULTS)

    async def on_blocked(url, resource_type, frame=None):
        blocked.append((url, resource_type))

    await install_network_guard(ctx, site.allow_domains, subresources, on_blocked)
    await install_dlp_mask(ctx)
    return ctx


@pytest.fixture
async def ctx(provider, site, blocked):
    context = await _guarded_context(provider, site, blocked)
    yield context
    await context.close()


@pytest.mark.all_engines
async def test_click_through_to_disallowed_host_is_blocked(ctx, site, blocked):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html")
    before = site.blocked_hits()
    await page.fill("#user", "kept")
    await page.click("#out")
    await page.wait_for_timeout(500)
    await assert_never_reached_blocked_host(page, site, before)
    assert blocked and blocked[0][0].startswith(site.blocked)
    assert urlparse(page.url).hostname == "localhost"
    assert await page.locator("#user").input_value() == "kept"  # the page was not replaced


@pytest.mark.all_engines
async def test_redirect_to_disallowed_host_is_blocked(ctx, site, blocked):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html")
    before = site.blocked_hits()
    await page.click("#redir")
    await page.wait_for_timeout(500)
    await assert_never_reached_blocked_host(page, site, before)
    assert blocked and blocked[0][0].startswith(site.blocked)
    assert urlparse(page.url).hostname == "localhost"


@pytest.mark.all_engines
async def test_allowed_navigation_passes(ctx, site, blocked):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html")
    await page.click("#next")
    await page.wait_for_url("**/page2.html")
    assert blocked == []


async def test_popup_to_disallowed_host_is_blocked(ctx, site, blocked):  # Review Focus 1
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html")
    before = site.blocked_hits()
    popups = []
    ctx.on("page", lambda p: popups.append(p))
    await page.click("#popup")
    await page.wait_for_timeout(1000)
    # Engines may not open the popup at all once its first navigation is cancelled.
    for popup in popups:
        await assert_never_reached_blocked_host(popup, site, before)
        assert urlparse(popup.url).hostname != "127.0.0.1"
    assert site.blocked_hits() == before
    assert blocked and blocked[0][0].startswith(site.blocked)
    assert urlparse(page.url).hostname == "localhost"  # the opener keeps its page


@pytest.mark.all_engines
async def test_mask_present_at_first_paint_in_page_and_iframe(ctx, site):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html", wait_until="commit")
    blur = "el => getComputedStyle(el).filter"
    assert "blur" in await page.locator("#pass").evaluate(blur)
    assert "blur" in await page.frame_locator("#f").locator("#fpass").evaluate(blur)
    assert "blur" not in await page.locator("#user").evaluate(blur)


async def test_subresource_allowlist_mode_blocks_cross_host_fetch(provider, site, blocked):
    context = await _guarded_context(provider, site, blocked, subresources="allowlist")
    try:
        page = await context.new_page()
        await page.goto(site.allowed + "/index.html")
        before = site.blocked_hits()
        outcome = await page.evaluate(
            "u => fetch(u, {mode: 'no-cors'}).then(() => 'ok', () => 'rejected')", site.blocked + "/page2.html"
        )
        assert outcome == "rejected" and site.blocked_hits() == before
        assert [b for b in blocked if b[0].startswith(site.blocked) and b[1] == "fetch"]
    finally:
        await context.close()


async def test_subresource_any_mode_lets_cross_host_fetch_through(provider, site, blocked):
    context = await _guarded_context(provider, site, blocked)
    try:
        page = await context.new_page()
        await page.goto(site.allowed + "/index.html")
        failures = []
        page.on("requestfailed", lambda r: failures.append(r.failure or ""))
        # The outcome itself is not asserted: Chromium's Private Network Access check may
        # refuse a loopback fetch from a guard-fulfilled document. The guard must not.
        await page.evaluate("u => fetch(u, {mode: 'no-cors'}).catch(() => null)", site.blocked + "/page2.html")
        assert blocked == [] and not [f for f in failures if "BLOCKED_BY_CLIENT" in f.upper()]
    finally:
        await context.close()


def test_remote_provider_requires_exactly_one_endpoint():
    with pytest.raises(ValueError):
        RemoteBrowserProvider()
    with pytest.raises(ValueError):
        RemoteBrowserProvider(ws_endpoint="ws://a", cdp_endpoint="http://b")

@pytest.mark.all_engines
async def test_allowed_redirect_is_followed(ctx, site, blocked, engine):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/redirect-in")
    assert await page.get_by_role("heading", name="Page Two").count() == 1 and blocked == []
    # Playwright's WebKit cannot fulfil a redirect, so the guard follows the chain itself
    # and the document keeps the original URL there.
    expected = "/redirect-in" if engine == "webkit" else "/page2.html"
    assert page.url.endswith(expected) and urlparse(page.url).hostname == "localhost"


@pytest.mark.all_engines
@pytest.mark.parametrize("path", ["/trick-backslash", "/trick-userinfo", "/trick-tab", "/trick-malformed"])
async def test_redirect_location_parser_differentials_cannot_leave_the_allowlist(ctx, site, blocked, path):
    page = await ctx.new_page()
    await page.goto(site.allowed + "/index.html")
    before = site.blocked_hits()
    try:
        await page.goto(site.allowed + path, timeout=10000)
    except Exception:
        pass  # a cancelled navigation may be reported as an error
    await page.wait_for_timeout(300)
    await assert_never_reached_blocked_host(page, site, before)
    assert urlparse(page.url).hostname == "localhost" and blocked


def test_navigation_allowed_rejects_malformed_urls():
    for url in ["http://[bad/x", "http://a b.com/", "http://localhost:99999/"]:
        assert navigation_allowed(url, ["*"]) is False


@pytest.mark.all_engines
async def test_page_on_loopback_can_fetch_from_its_own_origin(make_session, site):  # plan Review Focus 1
    gs = await make_session()
    await gs.goto(site.allowed + "/same_origin_fetch.html")
    await gs.wait_for("#fetched")
    assert (await gs.extract_text("#fetched")).value == "ok"
