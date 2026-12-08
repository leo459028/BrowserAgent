"""Context-level guards. They hold for every page of the context, including raw page use."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable, Literal, Sequence
from urllib.parse import quote, urljoin, urlparse, urlsplit, urlunsplit

from .policy import host_allowed

logger = logging.getLogger("browser_guard.guards")

__all__ = [
    "CONTEXT_DEFAULTS",
    "DEFAULT_MASK_SELECTORS",
    "BlockedCallback",
    "canonical_redirect_target",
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

# (url, resource_type, frame): frame is the Playwright Frame that issued the request, or None.
BlockedCallback = Callable[[str, str, Any], Awaitable[None]]

_PASS_SCHEMES = {"data", "blob", "about"}
_MAX_GUARD_REDIRECTS = 20
# Host names a browser and Python parse the same way: ASCII DNS labels or IP literals.
_PLAIN_HOST = re.compile(r"^(?:[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?|\[[0-9a-f:.]+\]|[0-9a-f:.]+)$")
_URL_SAFE = "/%:@!$&'()*+,;=~-._"


def _ambiguous(url: str) -> bool:
    """Characters on which Python's URL parser and browsers (WHATWG) disagree."""
    return "\\" in url or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url)


def navigation_allowed(url: str, allow_domains: Sequence[str]) -> bool:
    """Only http(s) URLs on an allowed host, or exactly about:blank, may be navigated to.

    URLs that browsers could parse differently from Python (backslashes, whitespace or
    control characters, non-ASCII or percent-encoded hosts, invalid ports) are refused.
    """
    if url == "about:blank":
        return True
    if not isinstance(url, str) or _ambiguous(url):
        return False
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        parsed.port  # raises ValueError on an invalid port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not host or not _PLAIN_HOST.match(host):
        return False
    return host_allowed(host, allow_domains)


def canonical_redirect_target(base: str, location: str) -> str | None:
    """Resolve a redirect Location to an absolute URL that every parser reads the same way.

    Returns None when the Location is ambiguous or malformed. The guard hands the browser
    this canonical form, never the original header, so the host that was checked is the
    host the browser goes to.
    """
    loc = location.strip("".join(chr(c) for c in range(0x21)))  # WHATWG strips C0 and space
    if not loc or _ambiguous(loc):
        return None
    try:
        parts = urlsplit(urljoin(base, loc))
        port = parts.port
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "@" in parts.netloc or "%" in parts.netloc:
        return None
    if not host or not _PLAIN_HOST.match(host):
        return None
    netloc = f"[{host.strip('[]')}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit(
        (
            parts.scheme,
            netloc,
            quote(parts.path or "/", safe=_URL_SAFE),
            quote(parts.query, safe=_URL_SAFE + "?"),
            quote(parts.fragment, safe=_URL_SAFE + "?#"),
        )
    )


def _request_frame(request: Any) -> Any:
    try:
        return request.frame
    except Exception:  # service worker or detached requests
        return None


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

    Playwright does not route redirect hops again, so checked requests are fetched here
    with redirects off. An allowed redirect is passed on with its Location rewritten to
    the canonical URL that was checked. Engines that cannot fulfil a redirect (WebKit)
    get the redirect chain followed inside the guard instead, each hop checked, and the
    final response delivered under the original URL.

    Blocked requests are stopped first and reported through on_blocked afterwards, so a
    failing reporter can never let a request through.
    """
    if subresources not in ("any", "allowlist"):
        raise ValueError("subresources must be 'any' or 'allowlist'")
    domains = tuple(allow_domains)
    try:
        engine = context.browser.browser_type.name if context.browser is not None else ""
    except Exception:
        engine = ""
    # Playwright's WebKit refuses to fulfil a request with a redirect status.
    can_fulfill_redirects = engine != "webkit"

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
        frame = _request_frame(request)
        if not navigation_allowed(url, domains):
            await _block(route, url, request.resource_type, is_navigation, frame)
            return
        if urlparse(url).scheme not in ("http", "https"):  # about:blank
            await route.continue_()
            return
        try:
            response = await route.fetch(max_redirects=0)
        except Exception as exc:
            logger.debug("guarded fetch failed for %s: %s", url, exc)
            await route.abort("failed")
            return
        if not 300 <= response.status < 400 or not response.headers.get("location"):
            await route.fulfill(response=response)
            return
        target = canonical_redirect_target(url, response.headers["location"])
        if target is None or not navigation_allowed(target, domains):
            await _block(route, target or response.headers["location"], request.resource_type, is_navigation, frame)
            return
        if not can_fulfill_redirects:
            await _follow_in_guard(route, request, response.status, target, is_navigation, frame)
            return
        headers = {k: v for k, v in response.headers.items() if k.lower() != "location"}
        headers["location"] = target
        await route.fulfill(response=response, headers=headers)

    async def _follow_in_guard(
        route: Any, request: Any, status: int, target: str, is_navigation: bool, frame: Any
    ) -> None:
        method, body = request.method, request.post_data_buffer
        for _ in range(_MAX_GUARD_REDIRECTS):
            if (status == 303 and method != "HEAD") or (status in (301, 302) and method == "POST"):
                method, body = "GET", None
            try:
                response = await context.request.fetch(target, method=method, data=body, max_redirects=0)
            except Exception as exc:
                logger.debug("guarded redirect fetch failed for %s: %s", target, exc)
                await route.abort("failed")
                return
            location = response.headers.get("location")
            if not 300 <= response.status < 400 or not location:
                await route.fulfill(response=response)
                return
            next_target = canonical_redirect_target(target, location)
            if next_target is None or not navigation_allowed(next_target, domains):
                await _block(route, next_target or location, request.resource_type, is_navigation, frame)
                return
            status, target = response.status, next_target
        await route.abort("failed")  # too many redirects

    async def _block(route: Any, url: str, resource_type: str, is_navigation: bool, frame: Any) -> None:
        if is_navigation:
            await route.fulfill(status=204, body="")
        else:
            await route.abort("blockedbyclient")
        try:
            await on_blocked(url, resource_type, frame)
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
