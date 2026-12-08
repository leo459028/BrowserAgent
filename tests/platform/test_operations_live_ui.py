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


def test_operations_page_has_action_approval_panel():
    html = TestClient(create_app()).get("/operations").text
    for element_id in ("action-approval-panel", "action-approval-kind", "action-approval-target",
                       "action-approval-value", "action-approval-url", "action-approval-reason",
                       "action-approval-countdown", "btn-approve-action", "btn-deny-action",
                       "action-approval-note"):
        assert f'id="{element_id}"' in html, element_id
    assert ">Approve Action</button>" in html and ">Deny Action</button>" in html
    assert "/action-approval" in html
    assert "No action is waiting for approval." in html
    assert "This action is no longer waiting." in html


def test_replay_includes_step_approval():
    import uuid
    from datetime import datetime, timezone
    from types import SimpleNamespace

    import browser_agent.api as api
    from browser_agent import models
    from browser_agent.auth import create_access_token, local_dev_actor_for_role

    approval = {"status": "approved", "approver": "approver@example.com", "reason": "looks fine"}
    now = datetime.now(timezone.utc)
    task = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        title="t", status="completed", correlation_id="cid", metadata_={}, artifacts=[],
        steps=[SimpleNamespace(id=uuid.uuid4(), step_no=1, action_type="click", target="#buy",
                               status="completed", input_data={}, output_data={"approval": approval},
                               error_message=None, created_at=now)],
    )

    class FakeResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class FakeSession:
        def get(self, entity, entity_id):
            return task if entity is models.Task and entity_id == task.id else None

        def execute(self, statement):
            return FakeResult()

        def close(self):
            return None

    app = create_app()
    app.dependency_overrides[api.get_session] = lambda: FakeSession()
    token = create_access_token(local_dev_actor_for_role("operator"))
    res = TestClient(app).get(f"/v1/tasks/{task.id}/replay", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.json()["steps_visual"][0]["approval"] == approval


PENDING = {"pending": True, "request_id": "req-1", "step_no": 4, "kind": "click", "target": "#buy-now",
           "original_target": "#buy", "strategy": "text", "confidence": 0.82, "value": None,
           "value_length": None, "url": "https://shop.example/cart", "reason": "purchase button",
           "rule_id": "purchase", "requested_at": 1796000000.0,
           "expires_at": 4070908800.0}  # Unix seconds, as the API sends them (2099-01-01)


def open_approval_page(p, post_status=200, get_status=200):
    html = TestClient(create_app()).get("/operations").text
    browser = p.chromium.launch()
    page = browser.new_page()
    page.add_init_script(FAKE_SOCKET)
    state = {"pending": dict(PENDING), "posts": [], "gets": 0}

    def handle(route):
        url = route.request.url
        if url.endswith("/operations"):
            return route.fulfill(status=200, content_type="text/html", body=html)
        if url.endswith("/v1/auth/local-token"):
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"access_token": "tok", "token_type": "bearer"}))
        if url.endswith("/live-stream/ticket"):
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ticket": "tk", "expires_in": 30}))
        if url.endswith("/v1/tasks/t1/action-approval") and route.request.method == "GET":
            state["gets"] += 1
            if get_status != 200:
                return route.fulfill(status=get_status, content_type="application/json",
                                     body=json.dumps({"detail": "approval broker unavailable"}))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["pending"]))
        if "/v1/tasks/t1/action-approval/" in url and route.request.method == "POST":
            state["posts"].append((url, json.loads(route.request.post_data or "{}")))
            state["pending"] = {"pending": False}
            body = {"resolved": True, "task_id": "t1", "request_id": "req-1", "approved": True}
            return route.fulfill(status=post_status, content_type="application/json",
                                 body=json.dumps(body if post_status == 200 else {"detail": "x"}))
        return route.fulfill(status=503, content_type="application/json", body="{}")

    page.route("http://ops.test/**", handle)
    page.goto("http://ops.test/operations", wait_until="domcontentloaded")
    return browser, page, state


def test_action_approval_panel_fills_and_approves():
    with sync_playwright() as p:
        browser, page, state = open_approval_page(p)
        assert page.locator("#btn-approve-action").is_disabled()
        assert page.locator("#btn-deny-action").is_disabled()
        page.evaluate("refreshActionApproval('t1')")
        assert page.locator("#action-approval-kind").inner_text() == "click"
        assert page.locator("#action-approval-countdown").inner_text().startswith("Expires in ")
        assert page.locator("#action-approval-target").inner_text() == "#buy-now · healed from #buy (text, 0.82)"
        assert page.locator("#action-approval-url").inner_text() == "https://shop.example/cart"
        assert page.evaluate("document.getElementById('action-approval-panel').dataset.requestId") == "req-1"
        assert page.locator("#btn-approve-action").is_enabled()
        page.fill("#action-approval-note", "ok to buy")
        page.click("#btn-approve-action")
        # The buttons are disabled as soon as the click lands; wait for the refresh after the POST instead.
        page.wait_for_function(
            "document.getElementById('action-approval-panel').innerText.includes('No action is waiting for approval.')")
        url, body = state["posts"][0]
        assert url.endswith("/v1/tasks/t1/action-approval/req-1")
        assert body == {"approved": True, "reason": "ok to buy"}
        assert page.locator("#btn-approve-action").is_disabled()
        browser.close()


def test_action_approval_409_names_the_stale_request():
    with sync_playwright() as p:
        browser, page, state = open_approval_page(p, post_status=409)
        page.evaluate("currentTaskId = 't1'")
        page.evaluate("refreshActionApproval('t1')")
        page.click("#btn-deny-action")
        page.wait_for_function(
            "document.getElementById('action-approval-panel').innerText.includes('This action is no longer waiting.')")
        assert state["posts"][0][1]["approved"] is False
        assert state["gets"] >= 2
        browser.close()


def test_live_approval_state_event_refreshes_the_panel():
    with sync_playwright() as p:
        browser, page, state = open_approval_page(p)
        page.evaluate("currentTaskId = 't1'")
        page.evaluate("startLiveStream('t1')")
        page.wait_for_function("window.__sockets.length > 0")
        page.evaluate("p => window.__emit(p)", {"type": "approval_state", "pending": True,
                                                 "request_id": "req-1", "task_id": "t1"})
        page.wait_for_function("document.getElementById('action-approval-panel').dataset.requestId === 'req-1'")
        browser.close()


def test_failed_approval_lookup_is_named_not_shown_as_idle():
    with sync_playwright() as p:
        browser, page, state = open_approval_page(p, get_status=503)
        page.evaluate("currentTaskId = 't1'")
        page.evaluate("renderActionApproval('t1', %s)" % json.dumps(PENDING))  # a stale pending view
        page.evaluate("refreshActionApproval('t1')")
        message = page.locator("#action-approval-message").inner_text()
        assert message.startswith("Approval state unavailable: 503"), message
        assert "No action is waiting for approval." not in page.locator("#action-approval-panel").inner_text()
        assert page.locator("#btn-approve-action").is_disabled()
        assert page.locator("#btn-deny-action").is_disabled()
        browser.close()


def test_unavailable_message_clears_when_the_lookup_works_again():
    with sync_playwright() as p:
        browser, page, state = open_approval_page(p)
        page.evaluate("currentTaskId = 't1'")
        page.evaluate("document.getElementById('action-approval-message').textContent = "
                      "'Approval state unavailable: 503'")
        state["pending"] = {"pending": False}
        page.evaluate("refreshActionApproval('t1')")
        assert page.locator("#action-approval-message").inner_text() == ""
        assert "No action is waiting for approval." in page.locator("#action-approval-panel").inner_text()
        browser.close()
