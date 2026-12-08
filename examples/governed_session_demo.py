"""browser_guard demo: one governed session against a local page, no infrastructure.

Run:  python examples/governed_session_demo.py [--out DIR] [--engine chromium|firefox|webkit]

It starts a local HTTP server, then drives one GovernedSession that:
  * fills a login form (the password is a secret argument and never recorded),
  * clicks a link to a host outside the allowlist (blocked and recorded),
  * clicks "Submit order", which a rule sends for approval (approved by a callback),
  * captures a redacted observation and a screenshot.
Every event is printed and written to <out>/events.jsonl.
"""

from __future__ import annotations

import argparse
import asyncio
import socket
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from browser_guard import ApprovalOutcome, Decision  # noqa: E402
from browser_guard.approval import CallbackApprovalGate  # noqa: E402
from browser_guard.artifacts import LocalArtifactStore  # noqa: E402
from browser_guard.browser import LocalBrowserProvider  # noqa: E402
from browser_guard.events import JsonlEventSink  # noqa: E402
from browser_guard.policy import Rule, RulePolicy  # noqa: E402
from browser_guard.session import GovernedSession, SessionConfig  # noqa: E402

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Demo Shop</title></head>
<body>
  <h1>Demo Shop</h1>
  <label>User <input id="user" name="user"></label>
  <label>Password <input id="pass" type="password" name="pass"></label>
  <a id="out" href="http://127.0.0.1:{port}/elsewhere">Leave the allowlist</a>
  <button id="submit" type="button" onclick="this.textContent='Order placed'">Submit order</button>
  <p>Support token: Bearer abcdefghijklmnop12345</p>
</body></html>
"""


class _Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.server_address[1]


def start_server() -> tuple[_Server, int]:
    holder: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            body = PAGE.format(port=holder["port"]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = _Server(("::", 0), Handler)
    holder["port"] = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, holder["port"]


async def approve(request, decision: Decision, state) -> ApprovalOutcome:
    print(f"  approval requested for {request.kind} {request.target} ({decision.reason}) -> approved")
    return ApprovalOutcome(True, approver="demo-operator", reason="approved in demo")


async def run(out: Path, engine: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    events_path = out / "events.jsonl"
    events_path.unlink(missing_ok=True)
    server, port = start_server()
    try:
        config = SessionConfig(
            allow_domains=["localhost"],
            browser=LocalBrowserProvider(engine),
            event_sink=JsonlEventSink(events_path),
            artifact_store=LocalArtifactStore(out / "artifacts"),
            policy=RulePolicy([Rule("submit-needs-approval", "require_approval", kind="click",
                                    text_matches=r"(?i)submit")]),
            approval_gate=CallbackApprovalGate(approve),
            labels={"demo": "governed_session"},
        )
        async with GovernedSession.open(config) as gs:
            await gs.goto(f"http://localhost:{port}/")
            await gs.fill("#user", "alice")
            await gs.fill("#pass", "demo-password", secret=True)
            await gs.click("#out")  # the context guard blocks the navigation
            await gs.click("#submit")  # require_approval -> callback approves
            observation = await gs.observe()
            shot = await gs.screenshot()
        print(f"observation (untrusted={observation.untrusted}):")
        print("  " + observation.aria_snapshot.replace("\n", "\n  "))
        print(f"screenshot: {shot.artifact.uri}")
    finally:
        server.shutdown()
        server.server_close()
    print(f"events: {events_path}")
    import json

    for line in events_path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        print(f"{event['seq']:>3} {event['type']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="scratch/browser_guard_demo", help="output directory")
    parser.add_argument("--engine", default="chromium", choices=["chromium", "firefox", "webkit"])
    args = parser.parse_args()
    asyncio.run(run(Path(args.out), args.engine))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
