"""The Operations Center takes its takeover buttons from the `paused` flag of each live frame.

The pause route's `takeover_state` event reaches only a socket open at that moment; the page restarts
its live socket on every task refresh, so the frames (which carry `paused`) must drive the buttons.
"""
from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

from browser_agent.api import create_app

FAKE_SOCKET = """
window.__sockets = [];
window.WebSocket = class {
  constructor(url) { this.url = url; window.__sockets.push(this); }
  send() {}
  close() {}
};
window.__emit = (payload) => window.__sockets.at(-1).onmessage({data: JSON.stringify(payload)});
"""

FRAME = {"type": "frame", "task_id": "t1", "step_no": 3, "action": "human_takeover",
         "url": "https://example.com/", "data": "data:image/jpeg;base64,AAAA"}


def test_dlq_panel_has_the_recover_stuck_tasks_button():
    html = TestClient(create_app()).get("/operations").text
    assert 'id="recover-stuck-tasks"' in html and ">Recover Stuck Tasks</button>" in html
    assert '"/v1/ops/tasks/recover-stuck"' in html


def test_live_frames_drive_the_takeover_buttons():
    html = TestClient(create_app()).get("/operations").text
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.add_init_script(FAKE_SOCKET)
        page.route("http://ops.test/**", lambda route: route.fulfill(
            status=200 if route.request.url.endswith("/operations") else 503,
            content_type="text/html" if route.request.url.endswith("/operations") else "application/json",
            body=html if route.request.url.endswith("/operations") else "{}"))
        page.goto("http://ops.test/operations", wait_until="domcontentloaded")
        page.evaluate("startLiveStream('t1')")
        assert page.locator("#btn-resume-takeover").is_disabled()

        page.evaluate("p => window.__emit(p)", {**FRAME, "paused": True})
        assert page.locator("#btn-resume-takeover").is_enabled()
        assert page.locator("#btn-pause-takeover").is_disabled()
        assert page.locator("#takeover-status-pill").inner_text() == "PAUSED (HITL)"

        page.evaluate("p => window.__emit(p)", {**FRAME, "action": "goto", "paused": False})
        assert page.locator("#btn-resume-takeover").is_disabled()
        assert page.locator("#btn-pause-takeover").is_enabled()
        assert page.locator("#takeover-status-pill").inner_text() == "AUTO"
        browser.close()
