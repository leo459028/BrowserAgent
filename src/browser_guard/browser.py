"""Browser providers: the session never launches a browser itself."""

from __future__ import annotations

from typing import Literal

from playwright.async_api import Browser, Playwright, async_playwright

__all__ = ["LocalBrowserProvider", "RemoteBrowserProvider"]

_ENGINES = ("chromium", "firefox", "webkit")


class _PlaywrightOwner:
    def __init__(self) -> None:
        self._running: dict[int, Playwright] = {}

    async def _start(self) -> Playwright:
        return await async_playwright().start()

    async def _stop(self, browser: Browser) -> None:
        pw = self._running.pop(id(browser), None)
        try:
            await browser.close()
        finally:
            if pw is not None:
                await pw.stop()


class LocalBrowserProvider(_PlaywrightOwner):
    """Launches a local browser of the given engine. release() also stops Playwright."""

    def __init__(self, engine: Literal["chromium", "firefox", "webkit"] = "chromium", headless: bool = True) -> None:
        super().__init__()
        if engine not in _ENGINES:
            raise ValueError(f"engine must be one of {_ENGINES}")
        self.engine = engine
        self.headless = headless

    async def acquire(self) -> Browser:
        pw = await self._start()
        try:
            browser = await getattr(pw, self.engine).launch(headless=self.headless)
        except BaseException:
            await pw.stop()
            raise
        self._running[id(browser)] = pw
        return browser

    async def release(self, browser: Browser) -> None:
        await self._stop(browser)


class RemoteBrowserProvider(_PlaywrightOwner):
    """Connects to a remote browser through a Playwright server (ws) or CDP (Chromium only)."""

    def __init__(self, ws_endpoint: str | None = None, cdp_endpoint: str | None = None, engine: str = "chromium") -> None:
        super().__init__()
        if bool(ws_endpoint) == bool(cdp_endpoint):
            raise ValueError("exactly one of ws_endpoint or cdp_endpoint is required")
        if engine not in _ENGINES:
            raise ValueError(f"engine must be one of {_ENGINES}")
        if cdp_endpoint and engine != "chromium":
            raise ValueError("cdp_endpoint requires engine='chromium'")
        self.ws_endpoint = ws_endpoint
        self.cdp_endpoint = cdp_endpoint
        self.engine = engine

    async def acquire(self) -> Browser:
        pw = await self._start()
        try:
            if self.cdp_endpoint:
                browser = await pw.chromium.connect_over_cdp(self.cdp_endpoint)
            else:
                browser = await getattr(pw, self.engine).connect(self.ws_endpoint)
        except BaseException:
            await pw.stop()
            raise
        self._running[id(browser)] = pw
        return browser

    async def release(self, browser: Browser) -> None:
        await self._stop(browser)
