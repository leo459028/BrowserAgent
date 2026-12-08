"""Shared fixtures for browser_guard core tests: a local two-host site and engine selection."""

from __future__ import annotations

import socket
import socketserver
import threading
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ENGINES = ["chromium", "firefox", "webkit"]


@dataclass
class Site:
    port: int
    allowed: str
    blocked: str
    allow_domains: list[str] = field(default_factory=lambda: ["localhost"])
    hits: list[tuple[str, str]] = field(default_factory=list)  # (Host header, path) of every request

    def blocked_hits(self) -> int:
        """Number of requests that reached the server through the blocked host name."""
        return sum(1 for host, _ in self.hits if host.startswith("127.0.0.1"))


class _DualStackServer(ThreadingHTTPServer):
    """Listens on IPv6 and IPv4 so both localhost (::1 or 127.0.0.1) and 127.0.0.1 reach it."""

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        socketserver.TCPServer.server_bind(self)  # skip getfqdn, which is slow on Windows
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


def _make_handler(blocked_origin: str, hits: list):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(FIXTURES), **kwargs)

        def log_message(self, format, *args):  # keep test output quiet
            pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            hits.append((self.headers.get("Host", ""), path))
            blocked_hostport = blocked_origin.split("//", 1)[-1]
            allowed_hostport = "localhost:" + blocked_hostport.rsplit(":", 1)[-1]
            redirects = {
                "/redirect-out": f"{blocked_origin}/page2.html",
                "/redirect-in": "/page2.html",
                # Parser differentials: Python's urljoin sees host localhost, a browser
                # (WHATWG URL parsing) sees 127.0.0.1.
                "/trick-backslash": "/\\" + blocked_hostport + "/page2.html",
                "/trick-userinfo": f"http://{blocked_hostport}\\@{allowed_hostport}/page2.html",
                "/trick-tab": "/\t/" + blocked_hostport + "/page2.html",
                "/trick-malformed": "http://[bad/page2.html",
            }
            if path in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[path])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            file = (FIXTURES / path.lstrip("/")).resolve()
            if file.suffix == ".html" and file.is_file() and FIXTURES.resolve() in file.parents:
                body = file.read_text(encoding="utf-8").replace("{{BLOCKED}}", blocked_origin).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

    return Handler


@pytest.fixture(scope="session")
def site():
    hits: list[tuple[str, str]] = []
    server = _DualStackServer(("::", 0), _make_handler("", hits))
    port = server.server_address[1]
    blocked = f"http://127.0.0.1:{port}"
    server.RequestHandlerClass = _make_handler(blocked, hits)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Site(port=port, allowed=f"http://localhost:{port}", blocked=blocked, hits=hits)
    finally:
        server.shutdown()
        server.server_close()


async def assert_never_reached_blocked_host(page, site, before: int) -> None:
    """The blocked document was neither requested from the server nor rendered.

    Engines differ in what page.url shows after an aborted navigation (Chromium commits
    an error page, chrome-error://chromewebdata/ or the blocked URL), so the check is on
    the server log and the rendered content rather than on the URL string.
    """
    assert site.blocked_hits() == before, site.hits[-5:]
    assert await page.get_by_role("heading", name="Page Two").count() == 0


def events(gs):
    return gs.config.event_sink.events


def types_of(gs):
    return [e.type for e in events(gs)]


async def close(gs):
    """Exit a session opened by make_session now; teardown then skips it."""
    if not getattr(gs, "_test_closed", False):
        gs._test_closed = True
        await gs._test_cm.__aexit__(None, None, None)


@pytest.fixture
async def make_session(site, engine, tmp_path):
    from browser_guard.artifacts import LocalArtifactStore
    from browser_guard.browser import LocalBrowserProvider
    from browser_guard.session import GovernedSession, SessionConfig

    opened = []

    async def factory(**overrides):
        kwargs = {
            "allow_domains": site.allow_domains,
            "browser": LocalBrowserProvider(engine),
            "artifact_store": LocalArtifactStore(tmp_path),
        }
        kwargs.update(overrides)
        cm = GovernedSession.open(SessionConfig(**kwargs))
        gs = await cm.__aenter__()
        gs._test_cm = cm
        opened.append(gs)
        return gs

    yield factory
    for gs in reversed(opened):
        try:
            await close(gs)
        except Exception:
            pass


def pytest_generate_tests(metafunc):
    if "engine" in metafunc.fixturenames:
        engines = ENGINES if metafunc.definition.get_closest_marker("all_engines") else ["chromium"]
        metafunc.parametrize("engine", engines)
