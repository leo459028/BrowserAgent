# Development & Testing Guide

This guide details local environment setup, testing procedures, module test catalogs, and bootstrapping workflows for contributors.

---

## Local Verification Commands

Run the primary automated quality gates:

```bash
# 1. Run all unit and integration tests
pytest -q

# 2. Verify clean Python bytecode compilation across all modules
python -m compileall src tests worker alembic

# 3. Check for trailing whitespace or formatting conflicts
git diff --check
```

---

## Test Suite Catalog (73 Modules, 500 Tests)

The project includes 73 test modules (30 platform modules under `tests/` with 103 tests, 14 `browser_guard` core modules under `tests/core/` with 128 tests, 29 platform-on-core modules under `tests/platform/` with 269 tests), counted with `pytest --collect-only -q` (v1.5.1). Without `TEST_REDIS_URL` the 27 Redis tests are skipped, and without `TEST_VAULT_ADDR` / `TEST_VAULT_TOKEN` the 4 Vault tests (469 run when neither is set). The suite covers edge cases, failure injection, security boundaries, and real browser runs. The table lists the documented platform modules; the core modules are catalogued in the next section.

| Test Module | Coverage & Verification Scope |
| :--- | :--- |
| `tests/test_v01_operations.py` | Operations Center template rendering, artifact serialization, task listings, and audit timelines. |
| `tests/test_v04_skillhub.py` | SkillHub registry metadata, step resolution, and skill version validation. |
| `tests/test_v05_auth_rbac.py` | Local development token issuance, role gates (`creator`, `approver`, `operator`, `admin`), and tenant artifact containment. |
| `tests/test_v06_reliability.py` | Idempotency keys, token bucket rate limiting, reliability backends, worker locks, and DLQ replay mechanics. |
| `tests/test_v10_operations_ui.py` | Base Operations Center UI interactions and state displays. |
| `tests/test_v10_auth_jwks.py` | RS256 JWKS verification logic, public key decoding, and token expiry validation. |
| `tests/test_v10_artifacts_s3.py` | S3/MinIO artifact storage backend, bucket initialization, and binary content retrieval. |
| `tests/test_v10_dlq_ops.py` | Dead Letter Queue single replay, bulk replay, and poisonous task quarantine isolation. |
| `tests/test_v10_replay.py` | Replay-Lite normalized event timelines combining audits, steps, and artifacts. |
| `tests/test_v11_tracing.py` | W3C `traceparent` parsing, Span lifecycle management, in-memory circular TraceBuffer, and trace inspector endpoints. |
| `tests/test_v11_alerts_webhook.py` | 7 real-time operational reliability rules, non-blocking asynchronous webhook forwarding, and admin test dispatch. |
| `tests/test_v11_visual_replay.py` | Visual Step Replay data structures, DOM summaries, thumbnail linkages, and span correlation. |
| `tests/test_v11_operations_ui.py` | Operations Center UI rendering: Alert Badge, Alerting Center, Trace Inspector, and Visual Step Replay tabs. |
| `tests/test_v12_scheduler.py` | 5-field Cron evaluation, distributed Redis leasing locks, anti-reentrancy concurrency policies (`skip`/`allow`), and automated task dispatching. |
| `tests/test_v12_session_vault.py` | Playwright `storage_state` serialization, multi-tenant credential isolation, automated session injection, and revocation. |
| `tests/test_v12_video_artifact.py` | Full-motion WebM browser screen video recording, artifact persistence, and video streaming endpoints. |
| `tests/test_v12_otlp_exporter.py` | Background asynchronous Batch Span Exporter, queue overflow protection, payload formatting, and metrics. |
| `tests/test_v12_apis.py` | Scheduled Tasks CRUD/Trigger, Session Vault query/revoke, Video streaming, and Kubernetes/OTLP readiness checks. |
| `tests/test_v13_features.py` | KMS envelope encryption (Local, AWS through an injected client, Vault through an injected transport), AES-256-GCM tenant AAD isolation, plaintext sessions rejected, multi-priority queue routing (`high`/`queued`/`batch`), live streaming and abort through `MemoryLiveHub` / `MemoryControlChannel`, and OIDC PKCE Code Flow SSO. Self-healing moved to `tests/core/test_healing.py`. |
| `tests/test_v14_features.py` | Cross-browser matrix dispatch (`chromium`, `firefox`, `webkit`), bidirectional remote takeover (HITL pause, click/type injection, resume, audit tracking) through the control channel, Zero-Trust Dynamic DLP token redaction (page masking is tested in `tests/core`), multi-cluster scheduling federation heartbeats, leader election, failover, and v1.4 API RBAC gates. |
| `tests/test_v14_playwright_e2e.py` | Real headless Chromium browser end-to-end verification of `/operations` page rendering, v1.4 badges, engine selection, HITL interaction controls, and screenshot artifact generation (`tests/artifacts/v14_operations_playwright_test.png`). |

---

## `browser_guard` Core Library Tests (`tests/core`, 128 Tests)

The core tests drive real headless browsers against HTML fixtures (`tests/core/fixtures/`) served by a local dual-stack HTTP server started by the test session; they need no Docker and no external network. The site has two host names for one server, `localhost` (allowed) and `127.0.0.1` (blocked), and records every request so tests can prove that nothing reached the blocked host.

```bash
# Browsers for all three engines (missing binaries fail the tests; they are not skipped)
playwright install --with-deps chromium firefox webkit

# Core tests only
pytest tests/core -q

# The demo the tests run
python examples/governed_session_demo.py
```

- Tests marked `@pytest.mark.all_engines` run on Chromium, Firefox and WebKit; the others run on Chromium. The `engine` fixture is parametrised in `tests/core/conftest.py`.
- `pytest-asyncio` runs with `asyncio_mode = "auto"` (see `pyproject.toml`).
- Core code runs on Python 3.11 (development host) and 3.12 (CI): no PEP 695 syntax.
- `opentelemetry-sdk` is a test-only dependency for `test_tracing.py`.

| Test Module | Coverage & Verification Scope |
| :--- | :--- |
| `tests/core/test_boundary.py` | Importing `browser_guard` loads none of `browser_agent`, `sqlalchemy`, `fastapi`, `redis`, `confluent_kafka`, `boto3`, `pydantic_settings`. |
| `tests/core/test_types.py` | `ActionRequest.recorded()` hides secret arguments, observations are untrusted, events serialise to one JSON line, the public names import from `browser_guard`. |
| `tests/core/test_redaction.py` | Default redaction rules (bearer, API key, card, JWT), literal secret replacement, recursive data redaction. |
| `tests/core/test_events.py` | Gapless `seq`, labels, redaction before the sink, `audit_failure` block / warn, JSON Lines sink. |
| `tests/core/test_policy.py` | `host_allowed` (empty denies, `*` allows, subdomains, look-alikes), strictest rule wins, bad regex fails at construction, approval gates. |
| `tests/core/test_guards.py` | Click-through, redirect and popup to a disallowed host blocked (server log proves no request reached it), redirect `Location` parser tricks (backslash, userinfo, tab, malformed) blocked, allowed redirect followed, allowed navigation passes, DLP mask at first paint in page and iframe, subresource allowlist mode, remote provider endpoint validation. |
| `tests/core/test_session_gate.py` | Live events with real durations, secret fill absent from events and HTML, secret scrubbed from Playwright errors, blocked schemes and hosts, empty / `*` allowlist, policy deny and policy error, approval granted / denied / timeout, budgets, audit sink failure blocks, concurrent actions serialised, custom kinds, `goto` redirecting off the allowlist, blocked third-party iframe does not fail `goto`, allowed redirect followed, malformed URL blocked, a short human-typed secret cannot corrupt structural event fields. |
| `tests/core/test_session_lifecycle.py` | Body exception ends the session with `status="error"`, `raw_page()` flagged once with guards still applied, screenshot / video / trace artifacts (trace marked unredacted), recording off by default, artifact path containment, `action_level_governed: false` on every event after `raw_page()`. |
| `tests/core/test_observe.py` | Redacted, untrusted observations; JPEG screenshot; a secret echoed by the page and masked-field values (page and iframe) never reach observations or HTML, checkbox values of masked selectors are not secrets. |
| `tests/core/test_control.py` | Abort, pause / human click and type / resume, human click cannot leave the allowlist, pause timeout aborts, human action outside a pause ignored, unsupported human action recorded, live frames and frame-sink errors. |
| `tests/core/test_healing.py` | Missing target healed and recorded, healed target re-evaluated by policy, `on_heal` deny / require_approval, fallback selectors first, no resolver means failure. |
| `tests/core/test_vault.py` | Round trip and revoke, other scope / other key cannot decrypt, exact 32-byte key and non-empty scope, plaintext entries rejected, no plaintext in storage, reads payloads written by the platform's `kms.py`, file store traversal and round trip, session save and reuse, `use_session` fails closed. |
| `tests/core/test_tracing.py` | One OpenTelemetry span per action without arguments; no-op without `opentelemetry`. |
| `tests/core/test_demo.py` | `examples/governed_session_demo.py` runs with no infrastructure and writes the expected event log without the demo password. |

## Platform-on-Core Tests (`tests/platform`, 269 Tests)

These tests run the real `TaskRunner`, event sink and adapters against a SQLite database (`tests/platform/conftest.py`: `StaticPool`, UUID compiled as `CHAR(32)`, ARRAY as JSON) and the same local HTTP site as `tests/core` (real Chromium, Firefox for the engine test). No Docker is needed except for the Redis modules (`test_control_live_redis.py`, `test_ticket_store_redis.py`, `test_action_approval_redis.py`) and the Vault module.

```bash
pytest tests/platform -q

# Redis control channel and live hub, including the cross-process test
# (host side, against the Compose Redis published on port 16379):
$env:TEST_REDIS_URL = "redis://localhost:16379/0"; pytest tests/platform/test_control_live_redis.py tests/platform/test_ticket_store_redis.py tests/platform/test_action_approval_redis.py -q
# Inside the api container TEST_REDIS_URL=redis://redis:6379/0 is already set:
docker compose exec -T api pytest tests/platform -q
```

### Vault Transit integration test

`tests/platform/test_kms_vault_integration.py` (4 tests) runs the Vault KMS provider and the session vault against a real Vault dev server. It is skipped unless `TEST_VAULT_ADDR` and `TEST_VAULT_TOKEN` are set; the module fixture enables the `transit` engine and creates the key `browser-agent-it-key`.

```powershell
docker compose -f docker-compose.vault.yml up -d
$env:TEST_VAULT_ADDR = "http://localhost:18200"; $env:TEST_VAULT_TOKEN = "dev-root-token"; pytest tests/platform/test_kms_vault_integration.py -q
docker compose -f docker-compose.vault.yml down
```

| Module | Coverage |
| :--- | :--- |
| `tests/platform/test_plan_steps.py` | Plan action → core `ActionRequest` kind mapping, unknown actions, `validate_caller_plan` reports every error, `StepTracker`. |
| `tests/platform/test_event_sink.py` | Step rows updated live, failed / denied / blocked steps, screenshot linked to its own step only, trace stored unredacted, `storage_state` writes no artifact row, resume and human actions collected, healed step, database errors propagate, `latest_attempt_steps`, async artifact store. |
| `tests/platform/test_vault_adapter.py` | Save / load round trip and row shape, newest session wins, sessions written by the old platform code still load, revoked not found, other tenant cannot load, unencrypted legacy artifact rejected. |
| `tests/platform/test_task_runner.py` | Multi-step plan with real per-step durations, `executing` committed before the browser starts, click leaving the allowlist blocked, revoked `use_session` never starts a browser, configured self-healing threshold, Firefox task, latest attempt shown, abort before start, control channel cleared, operator pause / click / resume recorded. |
| `tests/platform/test_failure_classes.py` | Failed step fails the task, blocked `goto`, revoked session, pause timeout aborts, browser death and audit sink failure are infrastructure, second attempt adds rows, deterministic failure not retried or sent to the DLQ, attempt numbers, lock extension and ownership, consumer `max_poll_interval`. |
| `tests/platform/test_control_live_memory.py` | In-process control channel and live hub: ordering, cross-thread wake-up, zero timeout, clear, frame payload keys, paused frame labelled `human_takeover`, latest frame first. |
| `tests/platform/test_control_live_redis.py` | The same cases against Redis, plus command key expiry, unreachable Redis raises `ControlUnavailable`, and the **cross-process test**: a pause sent from the test process reaches a `GovernedSession` running in a child process (`tests/platform/redis_session_child.py`). Skipped unless `TEST_REDIS_URL` is set. |
| `tests/platform/test_control_routes.py` | Pause / interact / resume / abort enqueue commands in order, live-frame, WebSocket frames (with a ticket since v1.5.1) and close on `aborted`, `503` when the channel is down, WebSocket close when the hub is down. |
| `tests/platform/test_caller_plans.py` | Valid caller plan stored and marked `source: caller`, invalid plan `422` with nothing written, empty plan `422`, plan `goto` outside the allowlist blocks the task, forged planner metadata dropped, matrix and schedule routes reject invalid plans, worker runs the caller plan and never falls back. |
| `tests/platform/test_allowlist.py` | Subdomains allowed, `*` allows all, empty blocks all, `/readyz` `checks.allowlist`, a task with an empty allowlist fails at its first `goto`. |
| `tests/platform/test_kms_fail_closed.py` | Exact 32-byte local key, AWS failures raise and round trip uses the client, Vault Transit calls and round trip, empty token / HTTP error raise, no mock key strings, status `unavailable` instead of raising, plaintext session rejected, `/readyz` `checks.kms`, sessions listed as `invalid`, trace download needs operator or admin. |
| `tests/platform/test_operations_live_ui.py` | Real Chromium against the rendered `/operations` page with a stand-in WebSocket: a live frame with `paused: true` enables **Resume Automation** and shows `PAUSED (HITL)`; `paused: false` returns to `AUTO`. v1.5.1: **Recover Stuck Tasks** button, `browser.select` / `browser.wait_for` in **Register built-in skills**, the page fetches a ticket before the socket, a `4401` close or a failed ticket request shows `Live stream not authorised` without polling, the **Action Approval** panel fills, approves and names a stale request (`409`), an `approval_state` event refreshes it, the replay carries the step `approval`. |
| `tests/platform/test_final_review_fixes.py` | A DLQ replay clears a stale control command; the live stream unsubscribes when the viewer disconnects (real uvicorn server); a task without sessions runs with a wrong-length local key. |
| `tests/platform/test_publish_after_commit.py` | Approve, DLQ replay and bulk replay publish only after the `queued` status is committed (the fake bus reads the task through its own connection, as the worker does); a failed approve publish returns the task to `pending_approval` with `task.queue_publish_failed`. |
| `tests/platform/test_schedule_toggle_roles.py` | An operator pauses and resumes a schedule (`PATCH {is_active}`); an operator changing name, cron, policy or template gets `403`; creator and admin still edit; approver gets `403`. |
| `tests/platform/test_run_ownership.py` | (v1.5.1) Unique lock owner per process, another owner cannot extend or release the lock, heartbeat sets `lost`, `run_id` written at start, sink and final status write fenced by `run_id`, a superseded run leaves the task untouched, lock loss aborts the run, the consumer neither retries nor DLQs a superseded run. |
| `tests/platform/test_recovery.py` | (v1.5.1) Reaper: live lock and grace period respected, requeue bookkeeping, lost steps `worker_lost`, recovery limit to the DLQ, lock released before publish, publish failure retried by the next sweep, stale `queued` republished once per window, no double requeue, attempt numbers continue (and restart for a DLQ replay), row lock on re-read, duplicate delivery changes nothing, `maybe_sweep` interval / lease / never raises. |
| `tests/platform/test_recovery_route.py` | (v1.5.1) `POST /v1/ops/tasks/recover-stuck`: creator `403`, operator gets the sweep result. |
| `tests/platform/test_last_step_pause.py` | (v1.5.1) A pause or abort sent during the last step is applied. |
| `tests/platform/test_live_stream_auth.py` | (v1.5.1) Ticket route (tenant `404`, store down `503`), single use, expiry, socket refusals `4401` (no ticket, unknown, other task, foreign origin) with `task.live_stream_denied`, valid ticket and same-origin streams, reused ticket, ticket required with auth disabled, `origin_allowed` cases, `LIVE_STREAM_ALLOWED_ORIGINS` from the environment, `live-frame` tenant `404`, ticket absent from logs and uvicorn log lines. |
| `tests/platform/test_ticket_store_redis.py` | (v1.5.1) `RedisTicketStore`: single use, TTL, expiry, unknown ticket, unreachable Redis. Skipped unless `TEST_REDIS_URL` is set. |
| `tests/platform/test_plan_actions_e2e.py` | (v1.5.1) `select` and `wait_for` run end to end in a real browser. |
| `tests/platform/test_action_approval.py` | (v1.5.1) Flagged step waits and continues, denial fails without DLQ, timeout fails, unflagged plan never reaches the gate, healed target needs approval with `on_heal`, pending record hides secrets and bearer tokens, abort during the wait ends `aborted`, an approver's reason `aborted` still fails, first decision wins, late / old-`request_id` decisions refused, record cleared, live-hub and broker failures. |
| `tests/platform/test_action_approval_routes.py` | (v1.5.1) `GET` / `POST /v1/tasks/{id}/action-approval`: pending or not, operator reads but cannot decide, decisions audited, wrong `request_id` and second decision `409`, other tenant `404`, broker down `503`, abort resolves a pending approval, the route never sets the abort marker. |
| `tests/platform/test_action_approval_redis.py` | (v1.5.1) `RedisApprovalBroker`: put / get / clear, TTLs, decision across two instances, first wins, decide after expiry refused, socket timeout above the `BLPOP` slice, unreachable Redis. Skipped unless `TEST_REDIS_URL` is set. |
| `tests/platform/test_dlp_status.py` | (v1.5.1) `masked_tasks_count` counts the tenant's masked tasks; the removed counters are absent. |
| `tests/platform/test_db_fixture_isolation.py` | (v1.5.1) The platform `db` fixture gives each session its own connection: a session closed in another thread does not roll back an open transaction. |
| `tests/platform/test_scheduler_invalid_plan.py` | (v1.5.1) A due schedule whose stored plan no longer validates is skipped with `scheduled_task.skipped` (`invalid_plan`); the other due schedules are still dispatched. |
| `tests/platform/test_kms_vault_integration.py` | (v1.5.1) Vault KMS provider and session vault against a real Vault dev server (see above). |

Helpers: `tests/platform/runner_helpers.py` (settings, run, plan injection, loaders), `tests/platform/control_live_cases.py` (cases shared by the memory and Redis modules).

### Using the library

```python
from browser_guard import GovernedSession, SessionConfig

async with GovernedSession.open(SessionConfig(allow_domains=["example.com"])) as gs:
    await gs.goto("https://example.com/")
    await gs.fill("#q", "query")
    result = await gs.extract_text("h1")        # redacted text
    obs = await gs.observe(screenshot=True)     # redacted, untrusted
```

Plug in your own adapters by implementing the protocols in `src/browser_guard/ports.py` (`EventSink`, `ArtifactStore`, `ApprovalGate`, `Policy`, `ControlChannel`, `FrameSink`, `BrowserProvider`, `KmsProvider`, `VaultStore`, `LocatorResolver`). Register extra action kinds with `gs.register_action(kind, executor)`; they go through the same gate.

---

## Docker Integration Testing

When validating containerized integration flows:

```bash
# Build and spin up containers
docker compose up -d --build

# Run test suite inside API container
docker compose exec -T api pytest -q
```

Docker Compose spins up:
- **PostgreSQL**: System of record for tasks, schedules, and audit trails.
- **Redis**: Reliability backend, rate limiting, distributed leasing locks, control channel and live hub (published on host port `16379` for host-side Redis tests; the `api` container has `TEST_REDIS_URL=redis://redis:6379/0`).
- **Kafka**: Multi-priority event streaming bus (`high`, `queued`, `batch`, `dlq`).
- **Artifacts**: a shared `artifacts` volume (`ARTIFACT_BACKEND=local`). For the S3 backend add MinIO with `docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build`.
- **API**: FastAPI Control plane and Operations Center at `http://localhost:8000/operations`.
- **Worker**: Asynchronous Kafka consumer and Playwright runner fleet.

---

## Bootstrap Script (`scripts/bootstrap.py`)

The bootstrap script performs essential initialization:
1. Executes database schema migrations via SQLAlchemy/Alembic.
2. Seeds default development tenant and user credentials (`ops@example.com`, etc.).
3. Verifies or creates the MinIO/S3 artifact bucket (`browser-agent`) when `ARTIFACT_BACKEND=s3`.
4. Pre-creates Kafka topics when `BOOTSTRAP_KAFKA_TOPICS=true`.
