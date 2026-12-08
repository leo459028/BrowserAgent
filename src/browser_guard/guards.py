"""Context-level guards. They hold for every page of the context, including raw page use."""

from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable, Literal, Sequence
from urllib.parse import urljoin, urlparse

from .policy import host_allowed

logger = logging.getLogger("browser_guard.guards")

__all__ = [
    "CONTEXT_DEFAULTS",
    "DEFAULT_MASK_SELECTORS",
    "BlockedCallback",
    "install_dlp_mask",
    "install_network_guard",
    "navigation_allowed",
]

# Service workers can issue requests the context route handler never sees.
CONTEXT_DEFAULTS: dict[str, Any] = {"service_workers": "block"}

# The selectors of browser_agent.services.dlp.DLP_CSS_MASK, in the same order.
DEFAULT_MASK_SELECTORS: tuple[str, ...] = (
    'input[type="password"]',
    '[data-sensitive="true"]',
    'input[name*="card"]',
    'input[name*="cvv"]',
    'input[name*="ssn"]',
    'input[autocomplete*="cc-"]',
)

_MASK_DECLARATIONS = (
    "filter: blur(8px) !important;"
    " background-color: #1a202c !important;"
    " color: transparent !important;"
    " text-shadow: none !important;"
)

BlockedCallback = Callable[[str, str], Awaitable[None]]

_PASS_SCHEMES = {"data", "blob", "about"}


def navigation_allowed(url: str, allow_domains: Sequence[str]) -> bool:
    """Only http(s) URLs on an allowed host, or exactly about:blank, may be navigated to."""
    if url == "about:blank":
        return True
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    return host_allowed(parsed.hostname or "", allow_domains)


async def install_network_guard(
    context: Any,
    allow_domains: Sequence[str],
    subresources: Literal["any", "allowlist"],
    on_blocked: BlockedCallback,
) -> None:
    """Stop navigations (main frame, sub-frames, popups) that leave the allowlist.

    A blocked navigation is answered with ``204 No Content`` by the guard itself, never
    by the disallowed host: browsers cancel a navigation that gets a 204 and keep the
    current document, so the page (and anything typed into it) stays where it was and a
    popup to a disallowed host does not open. Other requests are checked only with
    subresources="allowlist" and are aborted with "blockedbyclient".

    Blocked requests are stopped first and reported through on_blocked afterwards, so a
    failing reporter can never let a request through.
    """
    if subresources not in ("any", "allowlist"):
        raise ValueError("subresources must be 'any' or 'allowlist'")
    domains = tuple(allow_domains)

    async def handler(route: Any, request: Any) -> None:
        url = request.url
        try:
            is_navigation = request.is_navigation_request()
        except Exception:
            is_navigation = True  # fail closed: treat an unknown request as a navigation
        checked = is_navigation or (subresources == "allowlist" and urlparse(url).scheme not in _PASS_SCHEMES)
        if not checked:
            await route.continue_()
            return
        if not navigation_allowed(url, domains):
            await _block(route, url, request.resource_type, is_navigation)
            return
        if urlparse(url).scheme not in ("http", "https"):  # about:blank
            await route.continue_()
            return
        # Some engines follow redirects without routing the next hop again, so the
        # request is fetched here with redirects off and each Location is checked.
        try:
            response = await route.fetch(max_redirects=0)
        except Exception as exc:
            logger.debug("guarded fetch failed for %s: %s", url, exc)
            await route.abort("failed")
            return
        if 300 <= response.status < 400:
            location = response.headers.get("location")
            if location:
                target = urljoin(url, location)
                if not navigation_allowed(target, domains):
                    await _block(route, target, request.resource_type, is_navigation)
                    return
        await route.fulfill(response=response)

    async def _block(route: Any, url: str, resource_type: str, is_navigation: bool) -> None:
        if is_navigation:
            await route.fulfill(status=204, body="")
        else:
            await route.abort("blockedbyclient")
        try:
            await on_blocked(url, resource_type)
        except Exception as exc:  # the request is already blocked; never fail the route
            logger.warning("on_blocked callback failed for %s: %s", url, exc)

    await context.route("**/*", handler)


def _mask_script(mask_selectors: Sequence[str]) -> str:
    css = ",\n".join(mask_selectors) + " { " + _MASK_DECLARATIONS + " }"
    return f"""(() => {{
  const css = {json.dumps(css)};
  const install = () => {{
    const root = document.documentElement;
    if (!root) return false;
    if (!document.querySelector('style[data-browser-guard="dlp"]')) {{
      const style = document.createElement('style');
      style.setAttribute('data-browser-guard', 'dlp');
      style.textContent = css;
      (document.head || root).appendChild(style);
    }}
    return true;
  }};
  if (!install()) {{
    // No <html> element yet: install the moment the parser creates it.
    const observer = new MutationObserver(() => {{ if (install()) observer.disconnect(); }});
    observer.observe(document, {{ childList: true, subtree: true }});
  }}
  document.addEventListener('DOMContentLoaded', install, {{ once: true }});
  // Firefox reuses the Window of a frame's initial about:blank document for the next
  // same-origin document without running init scripts again; a listener on the window
  // still fires for that document.
  window.addEventListener('DOMContentLoaded', install, true);
}})();
"""


async def install_dlp_mask(context: Any, mask_selectors: Sequence[str] = DEFAULT_MASK_SELECTORS) -> None:
    """Install the masking stylesheet in every document and frame before first paint."""
    if not mask_selectors:
        return
    await context.add_init_script(script=_mask_script(mask_selectors))
