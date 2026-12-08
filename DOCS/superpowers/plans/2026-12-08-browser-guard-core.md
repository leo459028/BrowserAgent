# browser_guard Core Library (Phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `browser_guard`, an importable, infrastructure-free Python library that runs a governed browser session: one action gate, context-level guards, live event log, human control, session vault.

**Architecture:** A new import package `src/browser_guard/` beside the existing `src/browser_agent/`. A `GovernedSession` owns one Playwright browser context, installs context-wide guards, and sends every action through a single gate (control, budget, policy, approval, execute, record). Everything external is a port (protocol) with an in-memory or local-file default. The platform is not changed in this phase.

**Tech Stack:** Python, Playwright async API, `cryptography` (AES-256-GCM), pytest + pytest-asyncio, optional `opentelemetry-api`.

**Spec:** `DOCS/superpowers/specs/2026-12-08-governed-session-core-design.md` (sections 7, 8, 11, 12 "Core", 14, 16). Phase 2 (platform on core, spec section 9) gets its own plan after this one ships.

## Objectives and success criteria (AGENTS.md section 1)

1. `python examples/governed_session_demo.py` runs with no Docker, database, Redis or Kafka and prints a recorded event log.
2. `pytest tests/core -q` passes on Chromium, Firefox and WebKit.
3. `import browser_guard` loads none of `browser_agent`, `sqlalchemy`, `fastapi`, `redis`, `confluent_kafka`, `boto3`.
4. The existing suite is unchanged and green: `pytest -q`, `python -m compileall src tests worker alembic`, `git diff --check`.

**Verification entrypoint.** This phase changes no route, schema, table or Operations Center element, so `/operations` is not the verification surface. The alternative is the demo script (criterion 1) plus `tests/core`. `/operations` is covered only as a regression check through the existing `tests/test_v14_playwright_e2e.py` and `tests/test_v1*_operations_ui.py`.

**Data flow and state.** No API, payload, metadata or state-machine change. No Alembic migration.

## Global Constraints

- Core imports nothing from `browser_agent`, `sqlalchemy`, `fastapi`, `redis`, `confluent_kafka`, `boto3`, `pydantic_settings`. Runtime dependencies of the core: `playwright`, `cryptography`, standard library. `opentelemetry-api` is imported lazily and optional.
- Core reads no environment variables and has no module-level mutable singletons. All configuration arrives through `SessionConfig`.
- Async only. No sync facade.
- The development host runs Python 3.11.9 while `pyproject.toml` declares `>=3.12` and CI uses 3.12. Core code must run on both: no PEP 695 generics, no `type` statements.
- Playwright floor is raised to `>=1.49,<2` (`Locator.aria_snapshot`). Installed locally: 1.62.0.
- Fail closed: a policy that raises is a deny; a missing approval gate denies; an unavailable event sink blocks (default); a vault that cannot decrypt raises.
- Existing routes, payload keys, tables and Operations Center labels are untouched. `pyproject.toml` version stays `1.4.2`.
- Test fixtures use a local HTTP server only. No external network in `tests/core`.
- Commit after every task. Commit messages end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
- Deviation from the spec's code sample, kept deliberately: `allow_domains` is a field of `SessionConfig`, not of `RulePolicy`, because the allowlist is enforced at context level whatever policy is plugged in.

## Review Focus

Inputs the spec implies but does not test. Each has a test in the task named.

1. **Popup or `target=_blank` to a disallowed host.** Expected: blocked and recorded like any navigation; the session keeps acting on its original page. (Task 5)
2. **Exception raised inside the `async with` body.** Expected: `session.ended` is emitted with `status="error"`, the browser is released, the exception propagates. (Task 6)
3. **Secret value echoed in a Playwright error message.** Expected: the `action.failed` event and the raised exception text contain the placeholder, never the value. (Task 6)
4. **`goto` with a non-HTTP scheme (`file:`, `data:`, `javascript:`).** Expected: `NavigationBlocked`; only `http`, `https` and `about:blank` are navigable. (Task 6)
5. **Concurrent `act` calls on one session.** Expected: actions are serialised; event `seq` is gapless and each action's events are contiguous. (Task 6)

## File structure

```
src/browser_guard/
  __init__.py      public exports only
  errors.py        exception hierarchy
  types.py         dataclasses: ActionRequest, Decision, ActionResult, SessionEvent,
                   Observation, ControlCommand, StoredArtifact, ApprovalOutcome, SessionState
  ports.py         Protocols: Policy, ApprovalGate, EventSink, ArtifactStore, VaultStore,
                   KmsProvider, ControlChannel, FrameSink, BrowserProvider, LocatorResolver
  redaction.py     Redactor, DEFAULT_RULES, SECRET_PLACEHOLDER
  events.py        InMemoryEventSink, JsonlEventSink, EventRecorder
  policy.py        Rule, RulePolicy, host_allowed
  approval.py      DenyApprovalGate, CallbackApprovalGate
  browser.py       LocalBrowserProvider, RemoteBrowserProvider
  guards.py        install_network_guard, install_dlp_mask, DEFAULT_MASK_SELECTORS
  artifacts.py     LocalArtifactStore
  control.py       InProcessControlChannel
  healing.py       HeuristicLocatorResolver
  vault.py         LocalKmsProvider, SessionVault, InMemoryVaultStore, FileVaultStore
  tracing.py       action_span (optional OpenTelemetry)
  session.py       SessionConfig, GovernedSession, built-in action executors
tests/core/
  conftest.py      local site fixture, engine parametrisation, make_session factory
  fixtures/        index.html, page2.html, frame.html, healed.html
  test_*.py        one file per task
examples/governed_session_demo.py
```

---

### Task 1: Package skeleton, types, ports, boundary test

**Files:**
- Create: `src/browser_guard/__init__.py`, `errors.py`, `types.py`, `ports.py`
- Modify: `pyproject.toml`, `requirements.txt`
- Test: `tests/core/__init__.py`, `tests/core/test_boundary.py`, `tests/core/test_types.py`

**Interfaces — Produces:**

```python
# errors.py
class GuardError(Exception): ...
class PolicyDenied(GuardError): ...        # attrs: request, decision
class ApprovalDenied(GuardError): ...      # attrs: request, outcome
class ApprovalTimeout(ApprovalDenied): ...
class NavigationBlocked(GuardError): ...   # attrs: url
class SessionAborted(GuardError): ...      # attrs: reason
class BudgetExceeded(GuardError): ...      # attrs: budget ("max_actions" | "max_duration_seconds")
class AuditUnavailable(GuardError): ...
class ActionFailed(GuardError): ...        # attrs: request; __cause__ is the Playwright error
class VaultError(GuardError): ...

# types.py  (all frozen dataclasses except SessionState)
SECRET_PLACEHOLDER = "[SECRET]"
ActionRequest(kind: str, target: str | None = None, args: dict = {}, source: str = "api",
              secret_args: frozenset[str] = frozenset(), id: str = <uuid4 hex>,
              url: str | None = None, ts: float = <time.time()>, context: dict = {})
    .recorded() -> dict     # JSON-safe; every key in secret_args replaced by SECRET_PLACEHOLDER
    .secret_values() -> list[str]   # non-empty str values of secret args
Decision(verdict: Literal["allow","deny","require_approval"], reason: str = "", rule_id: str | None = None)
ApprovalOutcome(approved: bool, approver: str | None = None, reason: str = "")
StoredArtifact(uri: str, sha256: str, content_type: str, size_bytes: int, metadata: dict)
ActionResult(request_id: str, kind: str, value: Any = None, duration_ms: float = 0.0,
             healed: dict | None = None, artifact: StoredArtifact | None = None)
SessionEvent(session_id: str, seq: int, ts: float, type: str, payload: dict, labels: dict)
    .to_json() -> str
Observation(url: str, title: str, aria_snapshot: str, screenshot: bytes | None = None, untrusted: bool = True)
ControlCommand(type: Literal["pause","resume","abort","human_action"], payload: dict = {}, operator: str | None = None)
SessionState(session_id: str, url: str, action_count: int, started_at: float, action_level_governed: bool)  # mutable

# ports.py  (typing.Protocol, runtime_checkable)
Policy.evaluate(request: ActionRequest, state: SessionState) -> Awaitable[Decision]
ApprovalGate.request(request: ActionRequest, decision: Decision, state: SessionState) -> Awaitable[ApprovalOutcome]
EventSink.emit(event: SessionEvent) -> Awaitable[None]
ArtifactStore.write(session_id: str, artifact_type: str, data: bytes, *, suffix: str = "",
                    content_type: str = "application/octet-stream", metadata: dict | None = None) -> Awaitable[StoredArtifact]
ArtifactStore.read(uri: str) -> Awaitable[bytes]
VaultStore.put(scope: str, name: str, blob: bytes, meta: dict) -> Awaitable[None]
VaultStore.get(scope: str, name: str) -> Awaitable[tuple[bytes, dict] | None]
VaultStore.delete(scope: str, name: str) -> Awaitable[bool]
KmsProvider.name: str
KmsProvider.generate_data_key(key_id: str) -> Awaitable[tuple[bytes, bytes]]   # (plaintext 32 bytes, wrapped)
KmsProvider.decrypt_data_key(wrapped: bytes, key_id: str) -> Awaitable[bytes]
ControlChannel.receive(session_id: str, timeout: float) -> Awaitable[list[ControlCommand]]  # waits up to timeout when empty
FrameSink.publish(session_id: str, jpeg: bytes, meta: dict) -> Awaitable[None]
BrowserProvider.acquire() -> Awaitable[playwright.async_api.Browser]
BrowserProvider.release(browser) -> Awaitable[None]
LocatorResolver.resolve(page, request: ActionRequest, timeout_ms: int) -> Awaitable[dict | None]
    # None = no substitute. Otherwise {"target": str, "strategy": str, "confidence": float, "original_target": str}
```

- [ ] **Step 1: Write the failing tests**

```python
# tests/core/test_boundary.py
FORBIDDEN = ["browser_agent", "sqlalchemy", "fastapi", "redis", "confluent_kafka", "boto3", "pydantic_settings"]

def test_core_import_pulls_no_infrastructure():
    code = ("import sys, browser_guard, browser_guard.session, browser_guard.vault;"
            f"bad=[m for m in {FORBIDDEN!r} if m in sys.modules];print(bad);sys.exit(1 if bad else 0)")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": "src"})
    assert proc.returncode == 0, proc.stdout + proc.stderr

# tests/core/test_types.py
def test_recorded_request_hides_secret_args():
    req = ActionRequest(kind="fill", target="#pass", args={"value": "hunter2"}, secret_args=frozenset({"value"}))
    assert req.recorded()["args"] == {"value": SECRET_PLACEHOLDER}
    assert req.secret_values() == ["hunter2"]
    assert "hunter2" not in json.dumps(req.recorded())

def test_observation_is_always_untrusted():
    assert Observation(url="u", title="t", aria_snapshot="").untrusted is True

def test_event_serialises_to_one_json_line():
    line = SessionEvent("s", 1, 1.0, "session.started", {"a": 1}, {"attempt": "1"}).to_json()
    assert "\n" not in line and json.loads(line)["seq"] == 1
```

- [ ] **Step 2: Run to verify failure** — `pytest tests/core -q` → collection error, `No module named 'browser_guard'`.

- [ ] **Step 3: Create the four modules** with exactly the names above. `__init__.py` re-exports the public names; later tasks append to it. `browser_guard.session` and `browser_guard.vault` do not exist yet: create them as empty modules now so the boundary test imports them from the start.

- [ ] **Step 4: Packaging.** In `pyproject.toml`:
  - `[project] dependencies = ["playwright>=1.49,<2", "cryptography>=42.0,<51"]`
  - `[project.optional-dependencies] otel = ["opentelemetry-api>=1.20,<2"]`, and `server = [...]` holding every other runtime line of `requirements.txt` (not pytest).
  - `[tool.setuptools.packages.find] where = ["src"]`, `include = ["browser_guard*", "browser_agent*"]`.
  - `[tool.pytest.ini_options]`: add `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope = "function"`, `markers = ["all_engines: run on chromium, firefox and webkit"]`.
  - In `requirements.txt`: raise the playwright line to `playwright>=1.49,<2`, add `pytest-asyncio>=1.0,<2`.

- [ ] **Step 5: Run** — `pytest tests/core -q` → 4 passed. `pytest -q` → previous count plus 4, 0 failed.

- [ ] **Step 6: Commit** — `feat(core): add browser_guard package skeleton, types and ports`

---

### Task 2: Redaction

**Files:** Create `src/browser_guard/redaction.py` · Test `tests/core/test_redaction.py`

**Interfaces — Produces:**

```python
RedactionRule(name: str, pattern: re.Pattern, replacement: str)      # frozen dataclass
DEFAULT_RULES: tuple[RedactionRule, ...]   # bearer_token, api_key, credit_card, ssn, password_kv, jwt
class Redactor:
    def __init__(self, rules: Sequence[RedactionRule] = DEFAULT_RULES, enabled: bool = True)
    def text(self, value: str, extra_secrets: Sequence[str] = ()) -> str
    def data(self, value: Any, extra_secrets: Sequence[str] = ()) -> Any   # recursive over dict / list / tuple / str
```

The five existing patterns and replacements are copied verbatim from `src/browser_agent/services/dlp.py` (`DLP_RULES`). Add `jwt`: `\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b` → `[REDACTED_JWT]`. `extra_secrets` are literal strings replaced with `SECRET_PLACEHOLDER` before the rules run; empty strings are ignored. Unlike today's service, `Redactor` keeps no counters.

- [ ] **Step 1: Failing tests**

```python
def test_default_rules_redact_known_shapes():
    r = Redactor()
    assert r.text("Authorization: Bearer abcdefghijklmnop12345") == "Authorization: Bearer [REDACTED_TOKEN]"
    assert "sk-[REDACTED_KEY]" in r.text("key sk-abcdefghijklmnopqrstuvwx")
    assert r.text("4111 1111 1111 1234") == "****-****-****-1234"
    assert "[REDACTED_JWT]" in r.text("t=eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeKKF2QT4")

def test_extra_secrets_replaced_literally_and_first():
    assert Redactor().text("typed hunter2 here", extra_secrets=["hunter2", ""]) == f"typed {SECRET_PLACEHOLDER} here"

def test_data_recurses_and_preserves_non_strings():
    out = Redactor().data({"a": ["Bearer abcdefghijklmnop12345", 7], "b": None})
    assert out == {"a": ["Bearer [REDACTED_TOKEN]", 7], "b": None}

def test_disabled_redactor_still_removes_extra_secrets():
    assert Redactor(enabled=False).text("pw hunter2", extra_secrets=["hunter2"]) == f"pw {SECRET_PLACEHOLDER}"
```

- [ ] **Step 2:** Run → fails on import. **Step 3:** Implement. **Step 4:** Run → 4 passed.
- [ ] **Step 5: Commit** — `feat(core): add redactor`

---

### Task 3: Events

**Files:** Create `src/browser_guard/events.py` · Test `tests/core/test_events.py`

**Interfaces — Consumes:** `SessionEvent`, `EventSink`, `Redactor`, `AuditUnavailable`.
**Produces:**

```python
class InMemoryEventSink:   events: list[SessionEvent];  async def emit(event)
class JsonlEventSink:      def __init__(self, path: str | Path);  async def emit(event)   # appends one line, flushes
class EventRecorder:
    def __init__(self, session_id: str, sink: EventSink, redactor: Redactor,
                 audit_failure: Literal["block", "warn"] = "block", labels: dict[str, str] | None = None)
    async def emit(self, type: str, payload: dict, *, extra_secrets: Sequence[str] = ()) -> SessionEvent
```

`emit` assigns `seq` starting at 1 and increasing by 1, redacts the payload with `redactor.data(payload, extra_secrets)`, then calls the sink. A sink exception: in `"block"` raises `AuditUnavailable` from it; in `"warn"` logs a warning on logger `browser_guard.events` and returns the event. `seq` advances either way.

- [ ] **Step 1: Failing tests**

```python
async def test_seq_is_gapless_and_labels_attached():
    sink = InMemoryEventSink(); rec = EventRecorder("s1", sink, Redactor(), labels={"attempt": "2"})
    await rec.emit("session.started", {}); await rec.emit("action.requested", {"k": "v"})
    assert [e.seq for e in sink.events] == [1, 2] and sink.events[1].labels == {"attempt": "2"}

async def test_payload_is_redacted_before_reaching_sink():
    sink = InMemoryEventSink(); rec = EventRecorder("s1", sink, Redactor())
    await rec.emit("action.failed", {"error": "bad hunter2 Bearer abcdefghijklmnop12345"}, extra_secrets=["hunter2"])
    text = sink.events[0].to_json()
    assert "hunter2" not in text and "abcdefghijklmnop12345" not in text

async def test_block_mode_raises_audit_unavailable():
    class Broken:
        async def emit(self, event): raise OSError("disk full")
    with pytest.raises(AuditUnavailable):
        await EventRecorder("s1", Broken(), Redactor()).emit("action.requested", {})

async def test_warn_mode_continues(caplog):
    class Broken:
        async def emit(self, event): raise OSError("disk full")
    ev = await EventRecorder("s1", Broken(), Redactor(), audit_failure="warn").emit("action.requested", {})
    assert ev.seq == 1 and "disk full" in caplog.text

async def test_jsonl_sink_appends_parseable_lines(tmp_path):
    sink = JsonlEventSink(tmp_path / "e.jsonl"); rec = EventRecorder("s1", sink, Redactor())
    await rec.emit("a", {}); await rec.emit("b", {})
    assert [json.loads(l)["type"] for l in (tmp_path / "e.jsonl").read_text().splitlines()] == ["a", "b"]
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement. **Step 4:** Run → 5 passed.
- [ ] **Step 5: Commit** — `feat(core): add event sinks and recorder`

---

### Task 4: Policy and approval gates

**Files:** Create `src/browser_guard/policy.py`, `src/browser_guard/approval.py` · Test `tests/core/test_policy.py`

**Interfaces — Produces:**

```python
def host_allowed(host: str, allow_domains: Sequence[str]) -> bool
    # [] -> False. ["*"] -> True. Else case-insensitive exact match or host.endswith("." + domain). Port is not part of host.

Rule(id: str, effect: Literal["allow", "deny", "require_approval"], kind: str | None = None,
     target_matches: str | None = None, text_matches: str | None = None, url_matches: str | None = None)   # frozen
class RulePolicy:
    def __init__(self, rules: Sequence[Rule] = (), default: Literal["allow", "deny"] = "allow")
    needs_target_text: bool            # True when any rule sets text_matches
    async def evaluate(self, request, state) -> Decision

class DenyApprovalGate:      async def request(...) -> ApprovalOutcome(approved=False, reason="no approval gate configured")
class CallbackApprovalGate:  def __init__(self, fn: Callable[[ActionRequest, Decision, SessionState], Awaitable[bool | ApprovalOutcome]])
```

Matching: every non-`None` field of a rule must match (`kind` equality; the three `*_matches` are `re.search` against `request.target`, `request.context.get("target_text")`, `request.url`; a `None` subject never matches). Among matching rules the strictest effect wins: `deny` > `require_approval` > `allow`. With no match the decision is `default`, `rule_id=None`. Regexes compile in `Rule.__post_init__`, so a bad pattern fails at construction.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("host,domains,ok", [
    ("example.com", [], False), ("example.com", ["*"], True), ("example.com", ["example.com"], True),
    ("a.Example.com", ["example.com"], True), ("badexample.com", ["example.com"], False),
    ("example.com.evil.io", ["example.com"], False)])
def test_host_allowed(host, domains, ok): assert host_allowed(host, domains) is ok

async def test_strictest_matching_rule_wins():
    p = RulePolicy([Rule("a", "allow", kind="click"),
                    Rule("b", "require_approval", kind="click", text_matches=r"(?i)submit"),
                    Rule("c", "deny", kind="click", target_matches=r"#danger")])
    st = SessionState("s", "http://x", 0, 0.0, True)
    click = lambda **kw: ActionRequest(kind="click", **kw)
    assert (await p.evaluate(click(target="#ok", context={"target_text": "Next"}), st)).verdict == "allow"
    d = await p.evaluate(click(target="#b", context={"target_text": "Submit order"}), st)
    assert (d.verdict, d.rule_id) == ("require_approval", "b")
    assert (await p.evaluate(click(target="#danger", context={"target_text": "Submit"}), st)).rule_id == "c"

async def test_default_and_needs_target_text():
    assert RulePolicy().needs_target_text is False
    assert RulePolicy([Rule("b", "allow", text_matches="x")]).needs_target_text is True
    assert (await RulePolicy(default="deny").evaluate(ActionRequest(kind="click"), SessionState("s", "", 0, 0.0, True))).verdict == "deny"

def test_bad_regex_fails_at_construction():
    with pytest.raises(re.error): Rule("x", "deny", target_matches="(")

async def test_deny_gate_denies_and_callback_gate_wraps_bool():
    st = SessionState("s", "", 0, 0.0, True); req = ActionRequest(kind="click"); d = Decision("require_approval")
    assert (await DenyApprovalGate().request(req, d, st)).approved is False
    async def yes(r, dd, s): return True
    assert (await CallbackApprovalGate(yes).request(req, d, st)).approved is True
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement. **Step 4:** Run → all passed.
- [ ] **Step 5: Commit** — `feat(core): add rule policy and approval gates`

---

### Task 5: Browser providers, context guards, test site

**Files:**
- Create: `src/browser_guard/browser.py`, `src/browser_guard/guards.py`
- Create: `tests/core/conftest.py`, `tests/core/fixtures/index.html`, `page2.html`, `frame.html`
- Test: `tests/core/test_guards.py`
- Modify: `Dockerfile`, `.github/workflows/ci.yml` (install `chromium firefox webkit`)

**Interfaces — Produces:**

```python
class LocalBrowserProvider:
    def __init__(self, engine: Literal["chromium", "firefox", "webkit"] = "chromium", headless: bool = True)
    async def acquire() -> Browser;  async def release(browser) -> None      # release also stops Playwright
class RemoteBrowserProvider:
    def __init__(self, ws_endpoint: str | None = None, cdp_endpoint: str | None = None, engine: str = "chromium")
    # exactly one endpoint required, else ValueError

DEFAULT_MASK_SELECTORS: tuple[str, ...]   # the six selectors in DLP_CSS_MASK of services/dlp.py, in that order
BlockedCallback = Callable[[str, str], Awaitable[None]]    # (url, resource_type)
async def install_network_guard(context, allow_domains: Sequence[str],
                                subresources: Literal["any", "allowlist"], on_blocked: BlockedCallback) -> None
async def install_dlp_mask(context, mask_selectors: Sequence[str] = DEFAULT_MASK_SELECTORS) -> None
```

Guard rules:
- `install_network_guard` registers `context.route("**/*", handler)`. A request is a navigation when `request.is_navigation_request()`. Navigations (main frame and sub-frames) to a host failing `host_allowed` are aborted with `"blockedbyclient"` and reported through `on_blocked`. Non-navigation requests are checked the same way only when `subresources == "allowlist"`. `about:blank` and `data:` sub-resources are continued. Everything else continues.
- `install_dlp_mask` calls `context.add_init_script` with a script that inserts a `<style data-browser-guard="dlp">` element as early as `document.documentElement` exists (retry on `DOMContentLoaded` when it does not). The CSS body is the four declarations of today's `DLP_CSS_MASK` applied to the joined selectors.
- The caller creates the context with `service_workers="block"`; `guards.py` exports `CONTEXT_DEFAULTS = {"service_workers": "block"}` for `session.py` to use.

**Test site (`conftest.py`):**
- `site` (session scope): a `ThreadingHTTPServer` on port 0 serving `tests/core/fixtures/`. In served HTML the token `{{BLOCKED}}` is replaced by `site.blocked`. Extra route `/redirect-out` → `302` to `{site.blocked}/page2.html`. Attributes: `site.allowed = "http://localhost:<port>"`, `site.blocked = "http://127.0.0.1:<port>"`, `site.allow_domains = ["localhost"]`. The two hostnames give two distinct hosts with no DNS. If an engine cannot reach `localhost`, bind the server dual-stack rather than changing the scheme.
- `engine` fixture: parametrised by `pytest_generate_tests` to `["chromium", "firefox", "webkit"]` for tests marked `all_engines`, else `["chromium"]`. A missing browser binary fails the test; it is not skipped.
- `index.html` contains: `a#out` → `{{BLOCKED}}/page2.html`; `a#redir` → `/redirect-out`; `a#next` → `/page2.html`; `a#popup target=_blank` → `{{BLOCKED}}/page2.html`; `input#user`; `input#pass type=password`; `select#color` (red, green); `button#go` text `Go`; `button#submit` text `Submit order`; `p#leak` text `token Bearer abcdefghijklmnop12345`; `iframe#f src=/frame.html`. `frame.html` has `input#fpass type=password`. `page2.html` has `h1` text `Page Two`.

- [ ] **Step 1: Failing tests** (each builds a context directly: `LocalBrowserProvider(engine)`, `browser.new_context(**CONTEXT_DEFAULTS)`, installs both guards, collects `on_blocked` calls in a list)

```python
@pytest.mark.all_engines
async def test_click_through_to_disallowed_host_is_blocked(ctx, site, blocked):
    page = await ctx.new_page(); await page.goto(site.allowed + "/index.html")
    await page.click("#out"); await page.wait_for_timeout(500)
    assert urlparse(page.url).hostname == "localhost"
    assert blocked and blocked[0][0].startswith(site.blocked)

@pytest.mark.all_engines
async def test_redirect_to_disallowed_host_is_blocked(ctx, site, blocked):
    page = await ctx.new_page(); await page.goto(site.allowed + "/index.html")
    await page.click("#redir"); await page.wait_for_timeout(500)
    assert urlparse(page.url).hostname == "localhost" and blocked

@pytest.mark.all_engines
async def test_allowed_navigation_passes(ctx, site, blocked):
    page = await ctx.new_page(); await page.goto(site.allowed + "/index.html")
    await page.click("#next"); await page.wait_for_url("**/page2.html")
    assert blocked == []

async def test_popup_to_disallowed_host_is_blocked(ctx, site, blocked):          # Review Focus 1
    page = await ctx.new_page(); await page.goto(site.allowed + "/index.html")
    async with ctx.expect_page() as info: await page.click("#popup")
    popup = await info.value; await popup.wait_for_timeout(500)
    assert urlparse(popup.url).hostname != "127.0.0.1" and blocked

@pytest.mark.all_engines
async def test_mask_present_at_first_paint_in_page_and_iframe(ctx, site):
    page = await ctx.new_page(); await page.goto(site.allowed + "/index.html", wait_until="commit")
    blur = "el => getComputedStyle(el).filter"
    assert "blur" in await page.locator("#pass").evaluate(blur)
    assert "blur" in await page.frame_locator("#f").locator("#fpass").evaluate(blur)
    assert "blur" not in await page.locator("#user").evaluate(blur)

async def test_subresource_allowlist_mode_blocks_cross_host_fetch(provider, site):
    # context with subresources="allowlist"; page does fetch(site.blocked + "/page2.html") -> rejected, on_blocked called

def test_remote_provider_requires_exactly_one_endpoint():
    with pytest.raises(ValueError): RemoteBrowserProvider()
    with pytest.raises(ValueError): RemoteBrowserProvider(ws_endpoint="ws://a", cdp_endpoint="http://b")
```

- [ ] **Step 2:** Run → fails on import. **Step 3:** Implement providers and guards. **Step 4:** Run `pytest tests/core/test_guards.py -q` → all passed on three engines.
- [ ] **Step 5:** In `Dockerfile` and `.github/workflows/ci.yml` change `playwright install --with-deps chromium` to `playwright install --with-deps chromium firefox webkit`. The documentation already states workers need all three engines.
- [ ] **Step 6: Commit** — `feat(core): add browser providers and context-level guards`

---

### Task 6: GovernedSession and the action gate

**Files:**
- Create: `src/browser_guard/session.py` (replaces the empty module), `src/browser_guard/artifacts.py`
- Modify: `tests/core/conftest.py` (add `make_session`)
- Test: `tests/core/test_session_gate.py`, `tests/core/test_session_lifecycle.py`

**Interfaces — Consumes:** everything from Tasks 1 to 5.
**Produces:**

```python
class LocalArtifactStore:                      # artifacts.py
    def __init__(self, base_path: str | Path)
    async def write(...) -> StoredArtifact     # path: <base>/<session_id>/<artifact_type>-<sha256[:12]><suffix>; uri is the absolute path
    async def read(uri) -> bytes               # rejects a uri outside base_path with ValueError

@dataclass
class SessionConfig:
    allow_domains: Sequence[str]                               # required
    policy: Policy = field(default_factory=RulePolicy)
    browser: BrowserProvider = field(default_factory=LocalBrowserProvider)
    event_sink: EventSink = field(default_factory=InMemoryEventSink)
    artifact_store: ArtifactStore | None = None                # None -> LocalArtifactStore(tempfile.mkdtemp(prefix="browser-guard-"))
    approval_gate: ApprovalGate = field(default_factory=DenyApprovalGate)
    approval_timeout_seconds: float = 300.0
    redactor: Redactor = field(default_factory=Redactor)
    subresources: Literal["any", "allowlist"] = "any"
    mask_selectors: Sequence[str] = DEFAULT_MASK_SELECTORS
    record_video: bool = False
    record_trace: bool = False
    max_actions: int | None = None
    max_duration_seconds: float | None = None
    action_timeout_seconds: float = 30.0
    audit_failure: Literal["block", "warn"] = "block"
    storage_state: dict | None = None
    viewport: tuple[int, int] = (1440, 900)
    labels: dict[str, str] = field(default_factory=dict)
    session_id: str | None = None                              # None -> uuid4 hex
    # added by later tasks: control, frame_sink, pause_timeout_seconds (8); resolver, on_heal (9); vault, use_session (10)

class GovernedSession:
    @classmethod
    def open(cls, config: SessionConfig) -> AsyncContextManager["GovernedSession"]
    session_id: str;  state: SessionState;  config: SessionConfig
    async def act(self, request: ActionRequest) -> ActionResult
    async def goto(self, url: str) -> ActionResult
    async def click(self, target: str) -> ActionResult
    async def fill(self, target: str, value: str, *, secret: bool = False) -> ActionResult
    async def press(self, target: str, key: str) -> ActionResult
    async def select(self, target: str, value: str) -> ActionResult
    async def wait_for(self, target: str | None = None, *, ms: int | None = None) -> ActionResult
    async def extract_text(self, target: str) -> ActionResult        # value is redacted text
    async def screenshot(self, *, full_page: bool = True) -> ActionResult   # artifact set
    async def capture_html(self) -> StoredArtifact                   # redacted page HTML; emits artifact.written
    def register_action(self, kind: str, executor: Callable[[Page, ActionRequest], Awaitable[Any]]) -> None
    def raw_page(self) -> Page
```

**Gate, in this order, under one `asyncio.Lock` per session.** `ActionRequest` is frozen: wherever the gate "sets" a field it builds a working copy with `dataclasses.replace`, keeping the same `id`.

1. Set `request.url` to the page URL. Emit `action.requested` with `request.recorded()`. If this raises `AuditUnavailable`, nothing below runs.
2. Budget: `state.action_count >= max_actions` or elapsed `> max_duration_seconds` → emit `budget.exceeded`, raise `BudgetExceeded`. The session then refuses every further `act` with the same error.
3. `goto` pre-check: scheme must be `http` or `https`, or the URL is exactly `about:blank`; host must pass `host_allowed`. Otherwise emit `navigation.blocked`, raise `NavigationBlocked`.
4. Policy pre-check on the request as given. A policy exception counts as `Decision("deny", reason="policy error: ...")`. `deny` → emit `action.decided`, raise `PolicyDenied`.
5. For kinds with a target: wait for the target up to `action_timeout_seconds`. When `policy.needs_target_text` is true (attribute absent means false), put the element's inner text, trimmed to 200 characters, in `request.context["target_text"]` and evaluate the policy again. This final decision is the one emitted as `action.decided`.
6. `require_approval` → emit `approval.requested`; `await asyncio.wait_for(gate.request(...), approval_timeout_seconds)`; emit `approval.resolved`. Not approved → `ApprovalDenied`; timeout → `ApprovalTimeout`.
7. Execute. Success → `state.action_count += 1`, emit `action.completed` with `duration_ms` (measured around execution only) and the redacted value truncated to 2000 characters. Any exception → emit `action.failed`, raise `ActionFailed` from it. Both the event's `error` text and the `ActionFailed` message are passed through `redactor.text(..., extra_secrets=request.secret_values())`.

**Lifecycle:** `open` acquires the browser, creates the context with `CONTEXT_DEFAULTS`, viewport, `storage_state`, `record_video_dir` when enabled, installs both guards (the network guard's `on_blocked` emits `navigation.blocked`), starts tracing when `record_trace`, opens one page, emits `session.started` (`engine`, `allow_domains`, `labels`). Exit emits `session.ended` with `status` `"ok"`, `"error"`, `"aborted"` or `"budget_exceeded"`, writes the video artifact when enabled, writes the trace artifact with `metadata={"unredacted": True}` when enabled, then releases the browser. Cleanup runs in `finally`; a cleanup error is logged and never masks the body's exception. `raw_page()` sets `state.action_level_governed = False` and emits `raw.accessed` once.

**Event payload contract** (Phase 2 depends on these keys):

| Type | Payload keys |
| :--- | :--- |
| `action.requested` | `request` (`id`, `kind`, `target`, `args`, `source`, `url`) |
| `action.decided` | `request_id`, `verdict`, `reason`, `rule_id` |
| `approval.requested` / `approval.resolved` | `request_id`; resolved adds `approved`, `approver`, `reason`, `timed_out` |
| `action.completed` | `request_id`, `kind`, `duration_ms`, `value`, `artifact_uri` |
| `action.failed` | `request_id`, `kind`, `duration_ms`, `error`, `error_type` |
| `artifact.written` | `artifact_type`, `uri`, `sha256`, `content_type`, `size_bytes`, `unredacted` |
| `navigation.blocked` | `url`, `resource_type` |
| `session.ended` | `status`, `action_count`, `duration_ms`, `action_level_governed` |

**`make_session` fixture:** `async def make_session(**overrides) -> GovernedSession` building `SessionConfig(allow_domains=site.allow_domains, browser=LocalBrowserProvider(engine), artifact_store=LocalArtifactStore(tmp_path), **overrides)`, entering it, and closing every opened session at teardown. A key in `overrides` replaces the default of the same name. `conftest.py` also defines three helpers used by every later test file: `events(gs)` returns `gs.config.event_sink.events`, `types_of(gs)` returns their types, and `await close(gs)` exits the session now (teardown then skips it).

- [ ] **Step 1: Failing tests — gate** (`test_session_gate.py`)

```python
@pytest.mark.all_engines
async def test_actions_record_live_events_with_real_durations(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html")
    await gs.fill("#user", "alice"); await gs.select("#color", "green"); await gs.click("#next")
    assert types_of(gs)[:4] == ["session.started", "action.requested", "action.decided", "action.completed"]
    done = [e for e in events(gs) if e.type == "action.completed"]
    assert len(done) == 4 and len({e.payload["duration_ms"] for e in done}) > 1
    assert gs.state.action_count == 4

async def test_secret_fill_never_appears_in_events_or_html_artifact(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html")
    await gs.fill("#pass", "hunter2-s3cret", secret=True); art = await gs.capture_html()
    dump = "".join(e.to_json() for e in events(gs)) + (await gs.config.artifact_store.read(art.uri)).decode()
    assert "hunter2-s3cret" not in dump and "abcdefghijklmnop12345" not in dump

async def test_secret_in_playwright_error_is_scrubbed(make_session, site):            # Review Focus 3
    gs = await make_session(action_timeout_seconds=1); await gs.goto(site.allowed + "/index.html")
    with pytest.raises(ActionFailed) as exc: await gs.fill("#missing", "hunter2-s3cret", secret=True)
    failed = [e for e in events(gs) if e.type == "action.failed"][0]
    assert "hunter2-s3cret" not in str(exc.value) and "hunter2-s3cret" not in failed.to_json()

async def test_goto_outside_allowlist_and_bad_schemes_are_blocked(make_session, site):  # Review Focus 4
    gs = await make_session()
    for url in [site.blocked + "/index.html", "file:///etc/passwd", "data:text/html,<p>x", "javascript:alert(1)"]:
        with pytest.raises(NavigationBlocked): await gs.goto(url)
    assert types_of(gs).count("navigation.blocked") == 4 and gs.state.action_count == 0

async def test_empty_allowlist_blocks_everything_and_star_allows(make_session, site):
    with pytest.raises(NavigationBlocked): await (await make_session(allow_domains=[])).goto(site.allowed + "/index.html")
    await (await make_session(allow_domains=["*"])).goto(site.blocked + "/index.html")

async def test_policy_deny_and_policy_error_both_stop_the_action(make_session, site):
    gs = await make_session(policy=RulePolicy([Rule("no-go", "deny", kind="click", target_matches="#go")]))
    await gs.goto(site.allowed + "/index.html")
    with pytest.raises(PolicyDenied): await gs.click("#go")
    class Boom:
        async def evaluate(self, r, s): raise RuntimeError("x")
    with pytest.raises(PolicyDenied): await (await make_session(policy=Boom())).goto(site.allowed + "/index.html")

async def test_text_rule_requires_approval_and_default_gate_denies(make_session, site):
    rule = Rule("submit", "require_approval", kind="click", text_matches=r"(?i)submit")
    gs = await make_session(policy=RulePolicy([rule])); await gs.goto(site.allowed + "/index.html")
    await gs.click("#go")
    with pytest.raises(ApprovalDenied): await gs.click("#submit")
    assert "approval.requested" in types_of(gs)

async def test_approval_granted_and_timeout(make_session, site):
    rule = Rule("submit", "require_approval", kind="click", text_matches=r"(?i)submit")
    async def yes(r, d, s): return ApprovalOutcome(True, approver="bob")
    gs = await make_session(policy=RulePolicy([rule]), approval_gate=CallbackApprovalGate(yes))
    await gs.goto(site.allowed + "/index.html"); await gs.click("#submit")
    async def never(r, d, s): await asyncio.sleep(60)
    gs2 = await make_session(policy=RulePolicy([rule]), approval_gate=CallbackApprovalGate(never), approval_timeout_seconds=0.3)
    await gs2.goto(site.allowed + "/index.html")
    with pytest.raises(ApprovalTimeout): await gs2.click("#submit")

async def test_budget_stops_the_session(make_session, site):
    gs = await make_session(max_actions=1); await gs.goto(site.allowed + "/index.html")
    with pytest.raises(BudgetExceeded): await gs.click("#go")
    with pytest.raises(BudgetExceeded): await gs.click("#go")

async def test_audit_sink_failure_blocks_the_action(make_session, site):
    class Flaky(InMemoryEventSink):
        broken = False
        async def emit(self, event):
            if self.broken: raise OSError("down")
            await super().emit(event)
    sink = Flaky(); gs = await make_session(event_sink=sink); await gs.goto(site.allowed + "/index.html")
    sink.broken = True
    with pytest.raises(AuditUnavailable): await gs.fill("#user", "x")
    sink.broken = False
    assert await gs.raw_page().locator("#user").input_value() == ""

async def test_concurrent_acts_are_serialised(make_session, site):                    # Review Focus 5
    gs = await make_session(); await gs.goto(site.allowed + "/index.html")
    await asyncio.gather(gs.fill("#user", "a"), gs.select("#color", "red"), gs.click("#go"))
    evs = events(gs); assert [e.seq for e in evs] == list(range(1, len(evs) + 1))
    ids = [e.payload.get("request_id") or e.payload["request"]["id"] for e in evs if e.type.startswith("action.")]
    assert ids == sorted(ids, key=ids.index) and all(ids[i] == ids[i + 1] == ids[i + 2] for i in range(0, len(ids), 3))

async def test_custom_action_kind_goes_through_the_gate(make_session, site):
    gs = await make_session(policy=RulePolicy([Rule("no-hover", "deny", kind="hover")]))
    async def hover(page, req): await page.hover(req.target)
    gs.register_action("hover", hover); await gs.goto(site.allowed + "/index.html")
    with pytest.raises(PolicyDenied): await gs.act(ActionRequest(kind="hover", target="#go"))
    with pytest.raises(GuardError): await gs.act(ActionRequest(kind="unknown-kind"))
```

- [ ] **Step 2: Failing tests — lifecycle** (`test_session_lifecycle.py`)

```python
async def test_body_exception_still_ends_session_and_propagates(site, tmp_path):       # Review Focus 2
    sink = InMemoryEventSink()
    with pytest.raises(ZeroDivisionError):
        async with GovernedSession.open(SessionConfig(allow_domains=site.allow_domains, event_sink=sink)) as gs:
            await gs.goto(site.allowed + "/index.html"); 1 / 0
    assert sink.events[-1].type == "session.ended" and sink.events[-1].payload["status"] == "error"

async def test_raw_page_is_flagged_once_and_guards_still_apply(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html")
    page = gs.raw_page(); gs.raw_page(); await page.click("#out"); await page.wait_for_timeout(500)
    assert types_of(gs).count("raw.accessed") == 1 and gs.state.action_level_governed is False
    assert "navigation.blocked" in types_of(gs) and urlparse(page.url).hostname == "localhost"

async def test_screenshot_video_and_trace_artifacts(make_session, site):
    gs = await make_session(record_video=True, record_trace=True); await gs.goto(site.allowed + "/index.html")
    shot = (await gs.screenshot()).artifact
    assert shot.content_type == "image/png" and (await gs.config.artifact_store.read(shot.uri))[:4] == b"\x89PNG"
    await close(gs)
    written = {e.payload["artifact_type"]: e.payload for e in events(gs) if e.type == "artifact.written"}
    assert written["trace"]["unredacted"] is True and written["video"]["content_type"] == "video/webm"
    assert written["screenshot"]["unredacted"] is False

async def test_trace_and_video_off_by_default(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html"); await close(gs)
    assert not [e for e in events(gs) if e.type == "artifact.written"]

async def test_local_artifact_store_rejects_paths_outside_base(tmp_path):
    with pytest.raises(ValueError): await LocalArtifactStore(tmp_path / "a").read(str(tmp_path / "b" / "x"))
```

- [ ] **Step 3:** Run both files → fail on import.
- [ ] **Step 4:** Implement `artifacts.py`, then `session.py`. Built-in executors map one to one onto Playwright page and locator calls with `timeout=action_timeout_seconds * 1000`; `extract_text` returns `redactor.text(inner_text)`.
- [ ] **Step 5:** Run `pytest tests/core -q` → all passed. Run `pytest -q` → no existing test changed result.
- [ ] **Step 6: Commit** — `feat(core): add GovernedSession and the action gate`

---

### Task 7: Observation

**Files:** Modify `src/browser_guard/session.py` · Test `tests/core/test_observe.py`

**Interfaces — Produces:** `async def observe(self, *, screenshot: bool = False) -> Observation` on `GovernedSession`. `aria_snapshot` comes from `page.locator("body").aria_snapshot()`; `url`, `title` and `aria_snapshot` pass through the redactor. Emits `observation.captured` with `url`, `title`, `aria_snapshot_chars`, `has_screenshot`. `observe` is not an action: it takes the session lock but does not go through policy and does not count toward `max_actions`.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.all_engines
async def test_observation_is_redacted_untrusted_and_describes_the_page(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html"); obs = await gs.observe()
    assert obs.untrusted is True and "Submit order" in obs.aria_snapshot
    assert "abcdefghijklmnop12345" not in obs.aria_snapshot and "[REDACTED_TOKEN]" in obs.aria_snapshot
    assert obs.screenshot is None and gs.state.action_count == 1

async def test_observation_screenshot_shows_masked_password(make_session, site):
    gs = await make_session(); await gs.goto(site.allowed + "/index.html")
    obs = await gs.observe(screenshot=True)
    assert obs.screenshot[:3] == b"\xff\xd8\xff" and types_of(gs)[-1] == "observation.captured"
```

- [ ] **Step 2:** Run → `AttributeError: observe`. **Step 3:** Implement (screenshot is JPEG, quality 65). **Step 4:** Run → passed.
- [ ] **Step 5: Commit** — `feat(core): add redacted observations`

---

### Task 8: Control channel, human actions, live frames

**Files:** Create `src/browser_guard/control.py` · Modify `src/browser_guard/session.py` · Test `tests/core/test_control.py`

**Interfaces — Produces:**

```python
class InProcessControlChannel:
    async def send(self, session_id: str, command: ControlCommand) -> None
    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]   # drains; waits up to timeout if empty
# SessionConfig additions
control: ControlChannel | None = None
frame_sink: FrameSink | None = None
pause_timeout_seconds: float = 300.0
# GovernedSession addition
async def checkpoint(self) -> None     # runs the control check outside an action
```

Behaviour, applied at the start of every `act` (before step 1 of the gate) and in `checkpoint`. Commands are processed strictly in arrival order, including several drained in one `receive` call (a batch of `pause`, `human_action`, `resume` runs all three):
- `abort` → emit `control.aborted` (`reason`, `operator`), raise `SessionAborted`; the session refuses further actions with the same error and ends with `status="aborted"`.
- `pause` → emit `control.paused` (`operator`, `reason`), then loop on `receive(session_id, 0.3)` until `resume` (emit `control.resumed` with `operator`, `duration_seconds`), `abort`, or `pause_timeout_seconds` elapsed (emit `control.aborted` with `reason="pause_timeout"`, raise `SessionAborted`).
- `human_action` while paused → execute and emit `human.action`. Payload shapes are the platform's existing ones: `{"action":"click","x","y"}`, `{"action":"type","text"}`, `{"action":"press","key"}`, `{"action":"scroll","delta_x","delta_y"}`. Recorded payload: `action`, coordinates or key, `operator`, and for clicks `element` (tag, id, text trimmed to 80 characters, from `document.elementFromPoint`). Typed text is never recorded: the event carries `text: SECRET_PLACEHOLDER` and `text_length`. `RulePolicy` is not evaluated. A `human_action` received while not paused is ignored and emits nothing. An unknown `action` value emits `human.action` with `error="unsupported action"` and does nothing.
- Frames: when `frame_sink` is set, publish a JPEG (quality 65) after each completed or failed action and after each paused loop iteration that executed a human action, with `meta` `{"url", "paused", "request_id"}`. A frame sink exception is logged and ignored.

- [ ] **Step 1: Failing tests**

```python
async def test_abort_stops_next_action_and_ends_session_aborted(make_session, site):
    ch = InProcessControlChannel(); gs = await make_session(control=ch); await gs.goto(site.allowed + "/index.html")
    await ch.send(gs.session_id, ControlCommand("abort", {"reason": "operator"}, operator="ops@example.com"))
    with pytest.raises(SessionAborted): await gs.click("#go")
    with pytest.raises(SessionAborted): await gs.click("#go")
    await close(gs); assert events(gs)[-1].payload["status"] == "aborted"

@pytest.mark.all_engines
async def test_pause_human_actions_resume(make_session, site):
    ch = InProcessControlChannel(); gs = await make_session(control=ch); await gs.goto(site.allowed + "/index.html")
    box = await gs.raw_page().locator("#user").bounding_box()
    send = lambda t, p=None: ch.send(gs.session_id, ControlCommand(t, p or {}, operator="ops"))
    await send("pause", {"reason": "captcha"})
    await send("human_action", {"action": "click", "x": box["x"] + 5, "y": box["y"] + 5})
    await send("human_action", {"action": "type", "text": "otp-918273"})
    await send("resume")
    await gs.click("#go")
    assert await gs.raw_page().locator("#user").input_value() == "otp-918273"
    human = [e for e in events(gs) if e.type == "human.action"]
    assert human[0].payload["element"]["id"] == "user" and human[1].payload["text_length"] == 10
    assert "otp-918273" not in "".join(e.to_json() for e in events(gs))
    order = [t for t in types_of(gs) if t.startswith("control.")]
    assert order == ["control.paused", "control.resumed"]

async def test_human_click_cannot_leave_the_allowlist(make_session, site):
    # pause, human click at the centre of a#out, resume -> navigation.blocked recorded, page host still localhost

async def test_pause_timeout_aborts(make_session, site):
    ch = InProcessControlChannel(); gs = await make_session(control=ch, pause_timeout_seconds=0.5)
    await gs.goto(site.allowed + "/index.html"); await ch.send(gs.session_id, ControlCommand("pause"))
    with pytest.raises(SessionAborted) as exc: await gs.click("#go")
    assert exc.value.reason == "pause_timeout"

async def test_human_action_outside_pause_is_ignored(make_session, site):
    # send human_action type without pause, then act -> no human.action event, #user empty

async def test_frames_published_after_actions_and_sink_errors_ignored(make_session, site):
    class Sink:
        frames = []
        async def publish(self, session_id, jpeg, meta): self.frames.append((jpeg[:3], meta)); raise OSError("x")
    s = Sink(); gs = await make_session(frame_sink=s); await gs.goto(site.allowed + "/index.html"); await gs.click("#go")
    assert len(s.frames) == 2 and s.frames[0][0] == b"\xff\xd8\xff" and s.frames[0][1]["paused"] is False
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement. **Step 4:** Run `pytest tests/core -q` → all passed.
- [ ] **Step 5: Commit** — `feat(core): add control channel, human takeover and live frames`

---

### Task 9: Self-healing resolver

**Files:** Create `src/browser_guard/healing.py`, `tests/core/fixtures/healed.html` · Modify `src/browser_guard/session.py` · Test `tests/core/test_healing.py`

**Interfaces — Produces:**

```python
class HeuristicLocatorResolver:
    def __init__(self, confidence_threshold: float = 0.65)
    async def resolve(self, page, request, timeout_ms) -> dict | None
# SessionConfig additions
resolver: LocatorResolver | None = None
on_heal: Literal["allow", "require_approval", "deny"] = "allow"
```

Port `_extract_dom_candidates` and `_match_best_candidate` from `src/browser_agent/services/self_healing.py` to the async API without changing the scoring. The fallback-selector cascade also moves: `request.args.get("fallback_selectors", [])` is tried first, strategy `"fallback_cascade"`, confidence `1.0`. `request.args.get("instruction")` feeds the intent tokens. Strategy for the scored match is `"heuristic_feature_match"`.

Gate change (step 5): if the target is not visible within `min(action_timeout, 3 s)` and a resolver is configured, call it. A substitute replaces `request.target`, sets `request.context["healed"]`, emits `action.healed` (`request_id`, `original_target`, `target`, `strategy`, `confidence`). The final policy evaluation in step 5 then always runs on the healed request, whatever `needs_target_text` says. After it: `on_heal="deny"` → `PolicyDenied` with `rule_id="on_heal"`; `"require_approval"` → the verdict is raised to `require_approval` unless already `deny`. `ActionResult.healed` carries the same dict.

`healed.html`: `button#btn-continue-v2` text `Continue`, `button#delete-account` text `Delete account`.

- [ ] **Step 1: Failing tests**

```python
async def test_missing_target_is_healed_and_recorded(make_session, site):
    gs = await make_session(resolver=HeuristicLocatorResolver(), action_timeout_seconds=5)
    await gs.goto(site.allowed + "/healed.html")
    res = await gs.act(ActionRequest(kind="click", target="#btn-continue-old", args={"instruction": "click continue"}))
    assert res.healed["target"] == "#btn-continue-v2" and res.healed["confidence"] >= 0.65
    assert "action.healed" in types_of(gs)

async def test_healed_target_is_re_evaluated_by_policy(make_session, site):
    policy = RulePolicy([Rule("no-delete", "deny", kind="click", target_matches=r"#delete-account")])
    gs = await make_session(resolver=HeuristicLocatorResolver(), policy=policy, action_timeout_seconds=5)
    await gs.goto(site.allowed + "/healed.html")
    with pytest.raises(PolicyDenied):
        await gs.act(ActionRequest(kind="click", target="#delete-old", args={"instruction": "delete account"}))

async def test_on_heal_deny_and_require_approval(make_session, site):
    for mode, exc in [("deny", PolicyDenied), ("require_approval", ApprovalDenied)]:
        gs = await make_session(resolver=HeuristicLocatorResolver(), on_heal=mode, action_timeout_seconds=5)
        await gs.goto(site.allowed + "/healed.html")
        with pytest.raises(exc): await gs.act(ActionRequest(kind="click", target="#btn-continue-old", args={"instruction": "continue"}))

async def test_without_resolver_missing_target_fails(make_session, site):
    gs = await make_session(action_timeout_seconds=1); await gs.goto(site.allowed + "/healed.html")
    with pytest.raises(ActionFailed): await gs.click("#btn-continue-old")
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement. **Step 4:** Run → passed; `tests/test_v13_features.py` still green (the platform engine is untouched).
- [ ] **Step 5: Commit** — `feat(core): add heuristic locator resolver with policy re-evaluation`

---

### Task 10: Session vault

**Files:** Create `src/browser_guard/vault.py` (replaces the empty module) · Modify `src/browser_guard/session.py` · Test `tests/core/test_vault.py`

**Interfaces — Produces:**

```python
class LocalKmsProvider:
    name = "local"
    def __init__(self, master_key: bytes)          # len != 32 -> ValueError("master key must be exactly 32 bytes")
class InMemoryVaultStore;  class FileVaultStore: def __init__(self, base_path: str | Path)
class SessionVault:
    def __init__(self, store: VaultStore, kms: KmsProvider, scope: str, key_id: str = "local-kek-v1")
    async def save_state(self, name: str, storage_state: dict) -> dict     # returns the stored meta
    async def load_state(self, name: str) -> dict                           # missing or undecryptable -> VaultError
    async def revoke(self, name: str) -> bool
def encrypt_payload(payload: dict, scope: str, kms_name: str, key_id: str, dek: bytes, wrapped_dek: bytes) -> tuple[bytes, dict]
def decrypt_payload(blob: bytes, meta: dict, scope: str, dek: bytes) -> dict
# SessionConfig additions
vault: SessionVault | None = None
use_session: str | None = None          # loaded at open; requires vault, else ValueError
# GovernedSession addition
gs.vault.save(name: str) -> Awaitable[dict]     # bound helper: captures context.storage_state() and calls save_state
```

Wire format is byte-compatible with `src/browser_agent/crypto/kms.py`: blob = 12-byte nonce + AES-256-GCM ciphertext of the UTF-8 JSON, AAD = `scope` as UTF-8; the DEK is wrapped as 12-byte nonce + AES-256-GCM ciphertext under the master key with AAD = `key_id`; meta is `{"encryption": {"encrypted": True, "algorithm": "AES-256-GCM", "kms_provider", "kms_key_id", "encrypted_dek" (base64), "aad_tenant_bound": True, "version": "v1.3"}}`. Differences from today, all deliberate: no key padding or truncation; `scope` is required and non-empty (`ValueError`); meta without `"encrypted": True` is rejected with `VaultError` instead of being parsed as plaintext. `FileVaultStore` rejects a `scope` or `name` containing a path separator or `..`. Saving emits `artifact.written` with `artifact_type="storage_state"` and no payload content.

- [ ] **Step 1: Failing tests**

```python
KEY = bytes(range(32))
def vault(scope="tenant-a", store=None): return SessionVault(store or InMemoryVaultStore(), LocalKmsProvider(KEY), scope)

async def test_round_trip_and_revoke():
    v = vault(); await v.save_state("portal", {"cookies": [{"name": "sid", "value": "abc"}], "origins": []})
    assert (await v.load_state("portal"))["cookies"][0]["value"] == "abc"
    assert await v.revoke("portal") is True
    with pytest.raises(VaultError): await v.load_state("portal")

async def test_other_scope_and_other_key_cannot_decrypt():
    store = InMemoryVaultStore(); await vault("tenant-a", store).save_state("s", {"cookies": [], "origins": []})
    blob, meta = await store.get("tenant-a", "s"); await store.put("tenant-b", "s", blob, meta)
    with pytest.raises(VaultError): await vault("tenant-b", store).load_state("s")
    other = SessionVault(store, LocalKmsProvider(bytes(32)), "tenant-a")
    with pytest.raises(VaultError): await other.load_state("s")

def test_key_length_and_scope_are_enforced():
    for bad in [b"short", bytes(33)]:
        with pytest.raises(ValueError): LocalKmsProvider(bad)
    with pytest.raises(ValueError): SessionVault(InMemoryVaultStore(), LocalKmsProvider(KEY), "")

async def test_plaintext_meta_is_rejected():
    store = InMemoryVaultStore(); await store.put("tenant-a", "s", b'{"cookies":[]}', {})
    with pytest.raises(VaultError): await vault(store=store).load_state("s")

async def test_stored_blob_contains_no_plaintext():
    store = InMemoryVaultStore(); await vault(store=store).save_state("s", {"cookies": [{"value": "topsecretcookie"}], "origins": []})
    blob, meta = await store.get("tenant-a", "s"); assert b"topsecretcookie" not in blob and "topsecretcookie" not in json.dumps(meta)

async def test_reads_payload_written_by_existing_platform_code():
    from browser_agent.crypto.kms import LocalKmsProvider as Old, encrypt_session_vault_payload
    blob, meta = encrypt_session_vault_payload({"cookies": [], "origins": []}, tenant_id="tenant-a",
                                               provider=Old(KEY, "local-kek-v1"), key_id="local-kek-v1")
    store = InMemoryVaultStore(); await store.put("tenant-a", "s", blob, meta)
    assert await vault(store=store).load_state("s") == {"cookies": [], "origins": []}

def test_file_store_rejects_traversal(tmp_path):
    with pytest.raises(ValueError): asyncio.run(FileVaultStore(tmp_path).put("../x", "s", b"", {}))

async def test_session_saves_and_reuses_login_state(make_session, site):
    v = vault(); gs = await make_session(vault=v); await gs.goto(site.allowed + "/index.html")
    await gs.raw_page().evaluate("localStorage.setItem('who', 'alice')"); await gs.vault.save("portal"); await close(gs)
    gs2 = await make_session(vault=v, use_session="portal"); await gs2.goto(site.allowed + "/index.html")
    assert await gs2.raw_page().evaluate("localStorage.getItem('who')") == "alice"

async def test_use_session_missing_fails_closed(make_session):
    with pytest.raises(VaultError): await make_session(vault=vault(), use_session="nope")
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement. **Step 4:** Run `pytest tests/core -q` → all passed; `tests/core/test_boundary.py` still passes (the compatibility test imports `browser_agent` inside the test function only).
- [ ] **Step 5: Commit** — `feat(core): add session vault with fail-closed local KMS`

---

### Task 11: Optional OpenTelemetry spans

**Files:** Create `src/browser_guard/tracing.py` · Modify `src/browser_guard/session.py`, `requirements.txt` (add `opentelemetry-api>=1.20,<2` and `opentelemetry-sdk>=1.20,<2`; the SDK is a test-only dependency) · Test `tests/core/test_tracing.py`

**Interfaces — Produces:** `def action_span(request: ActionRequest, session_id: str) -> ContextManager`. With `opentelemetry-api` importable it opens a span named `browser_guard.action:<kind>` on tracer `"browser_guard"` with attributes `browser_guard.session_id`, `browser_guard.request_id`, `browser_guard.kind`, `browser_guard.source`; the gate sets status `ERROR` on any raised `GuardError`. Without the package it is a no-op context manager. The import is attempted inside the function, never at module import. No attribute carries `args` or `target`.

- [ ] **Step 1: Failing tests**

```python
async def test_each_action_is_a_span_without_arguments(make_session, site):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter(); provider = TracerProvider(); provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    gs = await make_session(); await gs.goto(site.allowed + "/index.html"); await gs.fill("#pass", "hunter2-s3cret", secret=True)
    spans = exporter.get_finished_spans()
    assert [s.name for s in spans] == ["browser_guard.action:goto", "browser_guard.action:fill"]
    assert "hunter2-s3cret" not in str([dict(s.attributes) for s in spans])

def test_action_span_is_noop_without_opentelemetry(monkeypatch):
    monkeypatch.setitem(sys.modules, "opentelemetry", None)
    with action_span(ActionRequest(kind="click"), "s"): pass
```

- [ ] **Step 2:** Run → fails. **Step 3:** Implement and wrap gate steps 2 to 7 in the span. **Step 4:** Run → passed.
- [ ] **Step 5: Commit** — `feat(core): add optional OpenTelemetry action spans`

---

### Task 12: Demo, documentation, quality gates

**Files:**
- Create: `examples/governed_session_demo.py`, `tests/core/test_demo.py`
- Modify: `README.md`, `DOCS/OVERVIEW.md`, `DOCS/ARCHITECTURE.md`, `DOCS/DEVELOPMENT.md`, `DOCS/IMPLEMENTATION_STATUS.md`, `DOCS/ROADMAP.md`, `DOCS/SECURITY_AND_POLICY.md`, `DOCS/CONFIGURATION.md`, `DOCS/manual_test.md`, `DOCS/TEST_REPORT.md`

- [ ] **Step 1: Failing test**

```python
def test_demo_runs_with_no_infrastructure(tmp_path):
    proc = subprocess.run([sys.executable, "examples/governed_session_demo.py", "--out", str(tmp_path)],
                          capture_output=True, text=True, env={**os.environ, "PYTHONPATH": "src"}, timeout=120)
    assert proc.returncode == 0, proc.stderr
    types = [json.loads(l)["type"] for l in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert types[0] == "session.started" and types[-1] == "session.ended"
    assert "navigation.blocked" in types and "approval.resolved" in types
    assert "demo-password" not in (tmp_path / "events.jsonl").read_text()
```

- [ ] **Step 2: Write the demo.** It starts its own `http.server` on a free port serving a page built in the script (a login form, a `Submit order` button, a link to `127.0.0.1`), then runs one session with `allow_domains=["localhost"]`, a `JsonlEventSink` at `<out>/events.jsonl`, a `require_approval` rule on `(?i)submit` approved by a callback gate, and performs: `goto`, `fill` user, `fill` password `demo-password` with `secret=True`, a click on the outbound link (blocked), `click` submit (approved), `observe`, `screenshot`. It prints one line per event (`seq type`) and the screenshot path. Default `--out` is `scratch/browser_guard_demo` (already gitignored).

- [ ] **Step 3:** Run `pytest tests/core/test_demo.py -q` → passed.

- [ ] **Step 4: Documentation.** Describe only what exists after this phase.
  - `README.md`: a "Use as a library" section with the demo command and a ten-line example; state that the platform does not run on the core yet.
  - `DOCS/ARCHITECTURE.md`: a "Governed Session Core (`browser_guard`)" section: the three-layer diagram from the spec, the gate order, the two governance levels and the `raw_page()` limit. Add the core rows to the Runtime Components table.
  - `DOCS/DEVELOPMENT.md`: `tests/core` in the catalog with one row per test file, the `all_engines` marker, the three-browser install command, the Python 3.11 / 3.12 note.
  - `DOCS/SECURITY_AND_POLICY.md`: a core section stating the defaults (empty allowlist denies, missing approval gate denies, audit failure blocks, trace is unredacted and off by default, human actions are recorded but not rule-checked).
  - `DOCS/CONFIGURATION.md`: a table of `SessionConfig` fields and defaults; note the core reads no environment variables; note the `server` and `otel` extras.
  - `DOCS/OVERVIEW.md`, `DOCS/IMPLEMENTATION_STATUS.md`, `DOCS/ROADMAP.md`: add the core library as delivered, Phase 2 as next, and link the spec and this plan from the OVERVIEW index.
  - `DOCS/manual_test.md`: add a "Core library verification (no Docker)" section with the demo command and what the output must show. The version header stays `v1.4.2`; the platform release number changes in Phase 2.
  - The existing mismatches listed in spec section 13 are fixed in Phase 2 together with the code they describe, except the self-healing threshold: correct `0.6` to `0.65` in `README`-linked docs now, since Task 9 fixes the value.

- [ ] **Step 5: Quality gates.** Run and record real output in `DOCS/TEST_REPORT.md` (date, commands, pass counts for `tests/core` per engine and for the whole suite, demo result, known limits: platform not yet on core, Docker run status):

```powershell
pytest tests/core -q
pytest -q
python -m compileall src tests worker alembic
git diff --check
python examples/governed_session_demo.py
```

Expected: 0 failed in both pytest runs; compileall exit code 0; no whitespace errors; demo exit code 0. If Docker Desktop is running, also `docker compose up -d --build` then `docker compose exec -T api pytest -q`; if it is not, say so in the report and do not record a container result.

- [ ] **Step 6: Parity check.** `README.md`, `DOCS/DEVELOPMENT.md` and `DOCS/TEST_REPORT.md` state the same test and module counts as the final `pytest -q` output.

- [ ] **Step 7: Commit** — `docs(core): add browser_guard demo, documentation and test report`

---

## Spec coverage

| Spec section | Task |
| :--- | :--- |
| 7 packaging, boundary | 1 |
| 8.1 session and action API, escape hatch | 6 |
| 8.2 action gate, budgets, errors | 4, 6 |
| 8.3 network allowlist, DLP mask, recording, empty allowlist | 5, 6 |
| 8.4 events, audit failure, OTel | 3, 6, 11 |
| 8.5 observation, redaction | 2, 7 |
| 8.6 control channel, human actions, frames | 8 |
| 8.7 target resolution, self-healing | 9 |
| 8.8 vault, fail-closed local KMS | 10 |
| 11 seams (`source` field, `BrowserProvider` hands out the browser, `observe`/`act`) | 1, 5, 6, 7 |
| 12 core tests, three engines | 5 to 10 |
| 13 phase 1 documentation | 12 |
| 16.1 no legacy decrypt path | 10 |

Not in this plan, by design: spec section 9 (platform migration), the AWS and Vault KMS providers (platform layer), and spec section 16.2 (plans carry no credentials), all Phase 2.
