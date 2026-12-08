"""The Operations Center takes its takeover buttons from the `paused` flag of each live frame.

The pause route's `takeover_state` event reaches only a socket open at that moment; the page restarts
its live socket on every task refresh, so the frames (which carry `paused`) must drive the buttons.
Since v1.5.1 the page fetches a single-use ticket before each socket open.
"""
import json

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
window.__close = (code) => window.__sockets.at(-1).onclose({code});
"""

FRAME = {"type": "frame", "task_id": "t1", "step_no": 3, "action": "human_takeover",
         "url": "https://example.com/", "data": "data:image/jpeg;base64,AAAA"}


def test_dlq_panel_has_the_recover_stuck_tasks_button():
    html = TestClient(create_app()).get("/operations").text
    assert 'id="recover-stuck-tasks"' in html and ">Recover Stuck Tasks</button>" in html
    assert '"/v1/ops/tasks/recover-stuck"' in html


def test_register_built_in_skills_lists_select_and_wait_for():
    html = TestClient(create_app()).get("/operations").text
    assert 'name: "browser.select"' in html and 'name: "browser.wait_for"' in html


def test_live_panel_fetches_a_ticket_and_names_the_refusal():
    html = TestClient(create_app()).get("/operations").text
    assert "/live-stream/ticket" in html and "Live stream not authorised" in html


def open_page(p, ticket_status=200):
    html = TestClient(create_app()).get("/operations").text
    browser = p.chromium.launch()
    page = browser.new_page()
    page.add_init_script(FAKE_SOCKET)
    requests = []

    def handle(route):
        url = route.request.url
        requests.append(url)
        if url.endswith("/operations"):
            return route.fulfill(status=200, content_type="text/html", body=html)
        if url.endswith("/v1/auth/local-token"):
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"access_token": "tok", "token_type": "bearer"}))
        if url.endswith("/live-stream/ticket"):
            body = {"ticket": "tk/+1", "expires_in": 30} if ticket_status == 200 else {"detail": "x"}
            return route.fulfill(status=ticket_status, content_type="application/json", body=json.dumps(body))
        return route.fulfill(status=503, content_type="application/json", body="{}")

    page.route("http://ops.test/**", handle)
    page.goto("http://ops.test/operations", wait_until="domcontentloaded")
    return browser, page, requests


def test_live_frames_drive_the_takeover_buttons():
    with sync_playwright() as p:
        browser, page, _ = open_page(p)
        page.evaluate("startLiveStream('t1')")
        assert page.evaluate("window.__sockets.at(-1).url").endswith("/v1/tasks/t1/live-stream?ticket=tk%2F%2B1")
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


def test_socket_closed_4401_shows_not_authorised_without_polling():
    with sync_playwright() as p:
        browser, page, requests = open_page(p)
        page.evaluate("startLiveStream('t1')")
        page.evaluate("window.__close(4401)")
        pill = page.locator("#live-status-pill")
        assert pill.text_content() == "Live stream not authorised"
        assert pill.get_attribute("class") == "status failed"
        page.wait_for_timeout(200)
        assert not any("/live-frame" in url for url in requests)
        browser.close()


def test_failed_ticket_request_shows_not_authorised_and_opens_no_socket():
    with sync_playwright() as p:
        browser, page, _ = open_page(p, ticket_status=403)
        page.evaluate("startLiveStream('t1')")
        assert page.locator("#live-status-pill").text_content() == "Live stream not authorised"
        assert page.evaluate("window.__sockets.length") == 0
        browser.close()
