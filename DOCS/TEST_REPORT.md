# Automated & End-to-End Test Report (v1.5.1)

*Last Updated: 2026-12-09 (v1.5.1: reliability and security hardening)*

---

## v1.5.1 — Reliability and Security Hardening — 2026-12-09

Branch `feat/v1.5.1-hardening`, plan `DOCS/superpowers/plans/2026-12-08-v1.5.1-hardening.md`. Host: Windows 10 Pro, Python 3.11.9, Playwright 1.62.0. All results below were observed on 2026-12-08/09; nothing is projected.

### 1. Host gates (commit `bdf8ad0`)

| Command | Result |
| :--- | :--- |
| `TEST_REDIS_URL=redis://localhost:16379/0 TEST_VAULT_ADDR=http://localhost:18200 TEST_VAULT_TOKEN=dev-root-token pytest -q` | `488 passed, 5 warnings in 473.37s (0:07:53)` (warnings: third-party deprecations) |
| `python -m compileall src tests worker alembic` | exit 0 |
| `git diff --check 47c5c7d HEAD` | no output |

Without the three env vars, 25 Redis tests and 4 Vault tests are skipped.

### 2. Docker Compose

Started with `ALLOWLIST_DOMAINS=example.com,example.org,api TASK_LOCK_TTL_SECONDS=30 docker compose up -d --build` (Kafka needed `docker compose restart zookeeper kafka api worker` after a stale ZooKeeper session). `GET /readyz` → `ready` (3 allowlisted domains, KMS `local`); OpenAPI `info.version` `1.5.1`.

| Command | Result |
| :--- | :--- |
| `docker compose exec -T api pytest -q` at `fcc4d8a` | `3 failed, 480 passed, 4 skipped` — see section 4 |
| `docker compose exec -T api pytest -q` at `bdf8ad0` | `484 passed, 4 skipped, 2 warnings in 349.42s (0:05:49)` (the 4 skipped are the Vault tests; no Vault env in the container) |

### 3. `/operations` walkthrough (`DOCS/manual_test.md` H1–H6)

| # | Item | Observed |
| :--- | :--- | :--- |
| H1 | Worker killed mid-task | Plan `goto` + 10 × `wait 3000`; `docker compose kill worker` at step 2+, then `up -d worker`. **Recover Stuck Tasks** before lock expiry → `Recovered: 0 requeued, 0 dead-lettered, 0 republished`. About 51 s after the kill the worker's sweep requeued it; task `completed` with `reliability.attempt` 2, `recovered_count` 1, `last_recovered_at`; audit `task.recovered` (`lost_run_id`, `steps_failed` 6, `reaper:…`). |
| H2 | Socket without ticket | From the page console: no ticket → close `4401`, `?ticket=abc` → `4401`; audit `task.live_stream_denied` with `ticket_missing` / `ticket_invalid`; `docker compose logs api` shows `live-stream?ticket=[REDACTED]`; the page's own live view kept streaming (`● LIVE STREAMING`). |
| H3 | Action approval | `require_approval` + `secret` fill on `http://api:8000/operations`: panel `Step 3 is waiting for approval.`, Kind `fill`, Value `[SECRET]`, countdown `Expires in 290s`. **Approve Action** with note `checked` → `completed`, replay step 3 `approved by approver@example.com — checked`, audit `task.action_approved`. **Deny Action** → `failed`, `ApprovalDenied`, `step_no` 3, step 4 `created`, no DLQ. **Abort** during the wait → `aborted`, `Aborted by operator@example.com`. The secret value is absent from audit rows and step output, present in `metadata.plan` and step `input_data` (documented). |
| H4 | `select` + `wait_for`, role target | Matrix on Chromium, Firefox, WebKit: each 4/4 steps `completed` (engine confirmed in `guard.session.started`). `timeout_ms: 0` → `422 timeout_ms must be a positive integer`; `select` without value → `422 select requires value`. |
| H5 | Pause during last step | **Pause & Take Over (HITL)** during the final 15 s wait → after it ended the pill showed `PAUSED (HITL)` with the task still `executing`; **Resume Automation** → `completed`, `human_intervened` true; audit `guard.control.paused`, `guard.control.resumed`, `task.human_intervened`. |
| H6 | DLP | Badge `DLP: Shielded (36)`, `Masked tasks` 36, `dlp-redacted-count` gone; `GET /v1/ops/dlp/status` has `masked_tasks_count`. Page reload: no console errors (only the video player's blob `206` abort). |
| R | Regression | `scripts/v14_comprehensive_browser_test.py` and `scripts/comprehensive_browser_test.py` with `BASE_URL=http://127.0.0.1:8000` → both SUCCESS (readiness 1.5.1, 7 alert rules, KMS, queues, approval → completed, PNG/WebM artifacts, Session Vault decrypt + revoke, schedule create + Run Now). **Register built-in skills** OK. Normal → `completed`; Fallback → `completed` (fallback used); SkillHub resolved → `completed`; Blocked domain → `blocked`. DLQ list `200`; Trace Inspector `200` (5 spans). |

### 4. Found and fixed during verification

- Approval countdown showed `Expired` at once: `expires_at` (Unix seconds) was parsed as milliseconds → `73e0edc`, with a UI test using seconds.
- `docker-compose.yml` hard-coded `ALLOWLIST_DOMAINS` and `TASK_LOCK_TTL_SECONDS`, so the walkthrough's `.env` change had no effect → `${VAR:-default}` in `fcc4d8a`.
- Container run failures: `test_get_ticket_store_selects_memory_by_default` read the ambient `RELIABILITY_STORE=redis`; `test_last_step_pause.py` / `test_run_ownership.py` failed about 1 run in 3 (`RunSuperseded` at `session.started`). Root cause, test-only: the platform `db` fixture shared one in-memory SQLite connection across threads, so a polling thread's session close rolled back the runner's uncommitted claim. Per-test file database plus `tests/platform/test_db_fixture_isolation.py` → `bdf8ad0`; 6 consecutive runs green afterwards.

### 4a. Final whole-branch review and fix pass

A fresh reviewer read `16e904d..76abf5b` against the plan and spec. No Critical finding. One Important finding, reproduced on the memory and Redis brokers: a pending-approval record was not tied to the run that created it — after a worker died in an approval wait, a decision for the orphaned request got `200` and `task.action_approved`; and an old run's gate timing out deleted the recovered run's record. Fixed in `10fba92` (tests first): `clear_pending(task_id, request_id)` is compare-and-delete in both brokers, and the reaper expires and clears the lost run's request before it requeues. The same commit adds: `timeout_ms` above `TASK_TIMEOUT_SECONDS` × 1000 → `422`; DLQ replay resets `recovered_count` / `recovery_pending`; the panel shows `Approval state unavailable: …` on a failed lookup; `LIVE_STREAM_TICKET_TTL_SECONDS` and `ACTION_APPROVAL_TIMEOUT_SECONDS` must be > 0.

A scoped re-review of `10fba92` found the panel message stayed after the lookup recovered, and that a stored schedule plan above a lowered `TASK_TIMEOUT_SECONDS` rolled back the whole scheduler batch. Both fixed in `9fb702e` (tests first; the schedule is skipped with `scheduled_task.skipped`, `reason` `invalid_plan`). `test_run_ownership.py::test_superseded_run_leaves_the_task_untouched` failed once under load during the fix pass; it and `test_lock_loss_during_the_run_aborts_it_as_superseded` polled from a thread and now trigger from a sink hook. `9fb702e` was not reviewed separately.

| Check (commit `9fb702e`) | Result |
| :--- | :--- |
| `TEST_REDIS_URL=… TEST_VAULT_ADDR=… TEST_VAULT_TOKEN=… pytest -q` (host) | `500 passed, 5 warnings in 488.44s (0:08:08)` |
| `python -m compileall src tests worker alembic`, `git diff --check 16e904d HEAD` | exit 0, no output |
| `docker compose up -d --build api worker`, `docker compose exec -T api pytest -q` | `496 passed, 4 skipped, 2 warnings in 415.69s (0:06:55)` |

The `/operations` walkthrough in section 3 was run before these two commits and was not repeated after them.

### 5. Known limits

- `secret` hides a value in events, audits and the approval panel, not in the stored plan (`metadata.plan`, step `input_data`).
- A late approval decision landing within milliseconds of the core's approval timeout can get `200` while the step is recorded as timed out.
- The action in flight when a run loses its lock may still complete on the target site.
- The page title still reads `Browser Agent v1.4 Operations Center`.
- Left for a follow-up by the final review: the `task.live_stream_denied` audit is a synchronous database write on the event loop with no rate cap; in memory mode with several processes the reaper can requeue a running task (Compose, K8s and Helm use Redis); the ticket store and reliability store Redis clients have no socket timeout; Step Replay does not show the approval wait time; the reaper closes a lost approval while holding the task row lock; the manual sweep has no tenant-scope test.
- `.env.production.example` keeps `APP_VERSION=1.2.0` (constrained by `tests/test_v11_compose_config.py`).

---

## v1.5.0 — Platform on `browser_guard` — 2026-12-08

Branch `feat/platform-on-core`, plan `DOCS/superpowers/plans/2026-12-08-platform-on-core.md` (13 tasks). Host: Windows 10 Pro, Python 3.11.9, Playwright 1.62.0. Container: Linux, Python 3.12.16, Chromium/Firefox/WebKit in the image. All results below were run on 2026-12-08; nothing here is projected.

### 1. Host gates (commit `ba5fe73`)

| Command | Result |
| :--- | :--- |
| `pytest -q` | `312 passed, 10 skipped, 4 warnings in 304.88s (0:05:04)` (the 10 skipped are `tests/platform/test_control_live_redis.py`, which need `TEST_REDIS_URL`) |
| `python -m compileall src tests worker alembic` | exit 0 |
| `git diff --check` | no output, exit 0 |

With `TEST_REDIS_URL=redis://localhost:16379/0` (Compose Redis) the Redis module ran on the host during Task 7: `pytest tests/platform/test_control_live_memory.py tests/platform/test_control_live_redis.py -q` → `17 passed in 16.53s`.

### 2. Docker Compose (commit `ba5fe73`)

| Command | Result |
| :--- | :--- |
| `docker compose up -d --build` | exit 0; `api`, `worker`, `postgres`, `redis`, `kafka`, `zookeeper` running |
| `GET /readyz` | `{"status":"ready","checks":{"allowlist":{"ready":true,"domains_count":2,"allow_all":false},"kms":{"ready":true,"provider":"local","message":"local key-encryption key is 32 bytes"}},"warnings":[]}` |
| OpenAPI `info.version` | `1.5.0` |
| `docker compose exec -T api pytest -q` (includes the Redis tests through `TEST_REDIS_URL`) | `322 passed, 2 warnings in 253.31s (0:04:13)` |

An earlier container run on the image built before the UI fix (`4986ac9` code) gave `321 passed, 2 warnings in 267.79s (0:04:27)`.

### 3. `/operations` walkthrough (API and worker in separate containers)

Driven in the desktop app's browser pane against `http://localhost:8000/operations`; tasks with caller plans were created through the API (the UI has no caller-plan form) and approved, paused, resumed and aborted with the UI buttons unless noted.

| # | Item | Observed |
| :--- | :--- | :--- |
| 1 | `/operations` loads | No console errors; all initial requests `200`. |
| 2 | Five-step caller plan, approval | Task created `pending_approval`; **Approve selected** `disabled` before selection, enabled after selecting the task; approved. Planner panel: Source `caller`, Validation `pass`, Fallback `not used`. First attempts failed on the plan itself: example.com no longer has an `h1` (`TimeoutError` after the 3 s probe), and `p` matches six elements (strict-mode `Error`); the guide now targets `p[lang="en"]`. |
| 3 | Live view, pause, takeover, resume | Status `executing`; frames arrived (`Step: 1 (goto)`). **Pause & Take Over (HITL)** → pill `PAUSED (HITL)`, `Step: 3 (human_takeover)`, frames every second. Click on the frame and **Send Keys** (`hello`) reached the worker (`guard.human.action` ×2, typed text `[SECRET]`). **Found:** **Resume Automation** stayed disabled — the page enabled it only on a `takeover_state` message, which reaches only a socket open at that moment, and the page restarts its socket on every refresh. Fixed in `ba5fe73` (frames carry `paused`; test `tests/platform/test_operations_live_ui.py`). After the fix: Resume enabled, pill `AUTO`, task `completed`; audit `guard.control.paused`, `guard.human.action` ×2, `guard.control.resumed`, `task.resumed_from_hitl`, `task.human_intervened`, `task.completed`. A pause pressed during the plan's last step is never applied (commands are read between steps). |
| 4 | Abort | Plan of `goto` + 10 × `wait 3000`; **Abort** while executing → alert "Abort signal dispatched…"; task `aborted` after step 5, steps 6–11 stay `created`, `metadata.abort_reason` `Aborted by operator@example.com`. |
| 5 | Visual Step Replay | Five step tabs; durations 268.989 / 8006.032 / 4.652 / 52.006 / 8007.652 ms; one screenshot, on step 4 only; step 3 value = the extracted English paragraph; WebM video plays (`readyState` 4, `currentTime` advanced). **Trace Inspector** **Lookup** on trace `d380a6ee…`: `browser.step:goto`, `wait`, `extract_text`, `screenshot`, `wait`. |
| 6 | Failed step | Click on `#does-not-exist` → `failed` within seconds (3 s healing probe), step 2 `failed`, step 3 `created`; `metadata.error.type` `TimeoutError`, `step_no` 2; `metadata.reliability.attempt` 1; not listed by `GET /v1/dlq/tasks`. |
| 7 | Invalid plan | `POST /v1/tasks` with `[{"action":"goto"}]` → `422` `{"detail":{"message":"invalid plan","errors":[{"step_no":1,"action":"goto","message":"goto requires url"}]}}`. |
| 8 | Session Vault | `save_session_as=manual-demo` → `completed`; `GET /v1/sessions` lists it `valid` (KMS `local`); `POST /v1/sessions/manual-demo/validate` → `valid: true`; `use_session` task `completed`; **Revoke** in the UI → `REVOKED`; a third `use_session` task → `failed`, `VaultError` "no stored session named 'manual-demo' in this scope", no browser step ran. **Found (pre-existing):** the first attempt of the third task stayed `queued`: consumer lag 0, task audit ends at `task.queued` — the approve route publishes to Kafka before its transaction commits, and the worker skipped the task as not yet `queued`. Re-created, it ran as above. Documented in `DOCS/RUNBOOK.md`; not fixed here. |
| 9 | Regression | **Register built-in skills** `200`; **Run Now** `200`; **Evaluate Due** "2 tasks dispatched, 6 skipped"; **Test Dispatch** `200`; **Refresh DLQ**, queues, DLP, federation, sessions, metrics `200`. Scenarios: Normal, `Planner fallback` (fallback used), `SkillHub resolved`, `SkillHub missing` → `completed`; `Blocked domain task` → `blocked` (`domain not allowlisted`). **Fan-out Matrix** → 3 tasks; Chromium, Firefox, WebKit `COMPLETED` / `PASS` / 100 in the matrix table. **Found (pre-existing, also on `main`):** the schedule **Pause** / **Resume** button sends `operator`; `PATCH /v1/scheduled-tasks/{id}` requires `creator`/`admin` → `403 insufficient role`. **Create Schedule** needs its name and cron fields filled. |
| 10 | Smoke script (`DOCS/manual_test.md`) | Ran to `v1.5.0 Verification Completed Successfully!` (readiness, KMS `active`, DLP, federation, invalid plan `422`, caller-plan task with screenshot on step 3 only, control channel pause/resume, matrix of 3). |

### 4. Test catalog

325 tests in 57 modules after the fix pass (322 in 56 at `ba5fe73`): 126 core tests (`tests/core/`, 14 modules, three engines), 96 platform-on-core tests (`tests/platform/`, 13 modules: final review fixes 3, allowlist 6, caller plans 8, control/live memory 7, control/live Redis 10, control routes 5, event sink 12, failure classes 12, KMS fail closed 11, operations live UI 1, plan steps 5, task runner 10, vault adapter 6), and the platform modules under `tests/`.

Deleted or rewritten tests, with the reason:

| Test | Change | Reason |
| :--- | :--- | :--- |
| `test_v13_features.py::test_heuristic_self_healing_fallback_cascade`, `::test_heuristic_self_healing_dom_feature_matching` | deleted | `services/self_healing.py` removed; healing is `browser_guard.healing`, covered by `tests/core/test_healing.py`. |
| `test_v14_features.py::test_zero_trust_dlp_page_masking` (and its FakePage/FakeLocator) | deleted | `dlp.mask_page` removed; masking is context-level in the core (`tests/core/test_guards.py`). |
| `test_v13_features.py::test_live_telemetry_broadcaster_publish_and_abort`, `::test_task_abort_api_and_broadcaster_event`, `test_v14_features.py::test_remote_takeover_broadcaster_pause_action_and_resume` | retargeted | `services/live_telemetry.py` removed; frames go through `MemoryLiveHub`, commands through `MemoryControlChannel`. |
| `test_v13_features.py::test_plaintext_session_backward_compatibility` | replaced by `test_plaintext_session_is_rejected` | KMS fails closed: unencrypted sessions are rejected. |
| `test_v13_features.py::test_kms_providers_status_and_mock_capabilities` | rewritten | No mock fallback keys; AWS and Vault use an injected `client` / `post`. |
| `test_v13_features.py::test_helm_chart_files_structure` | version set extended | Accepts `1.5.0`. |
| `test_worker_runner.py`, `test_v06_reliability.py` fakes | signature | `run_task(..., attempt=1)`. |

### 4a. Final whole-branch review and fix pass

A fresh reviewer (separate context) read `0fb6564..5f6ea9d` against the plan and spec. No Critical findings. Three Important findings were reproduced by tests that failed first, then fixed (`tests/platform/test_final_review_fixes.py`):

- A stale Pause/Abort left in the control channel reached a later DLQ replay → `POST /v1/dlq/tasks/{id}/replay` now clears the channel.
- A live-stream viewer that disconnected while no frame flowed was never unsubscribed (a Redis pubsub connection and a thread per viewer) → the WebSocket now watches for the disconnect (test against a real uvicorn server).
- A wrong-length local KMS key failed every task → the vault is built only for tasks with `use_session` / `save_session_as`.

After the fixes: `TEST_REDIS_URL=redis://localhost:16379/0 pytest -q` → `325 passed, 5 warnings in 340.31s (0:05:40)`.

### 5. Known limits

- A worker that dies mid-task leaves the task in `executing`; nothing re-queues it.
- A retry after an infrastructure error replays the plan from its first step.
- `WS /v1/tasks/{id}/live-stream` has no authentication (open item in `DOCS/SECURITY_AND_POLICY.md`).
- The Vault KMS provider is tested against a stubbed transport only (no real Vault server in these runs).
- `masked_elements_count` in `GET /v1/ops/dlp/status` is not driven by task execution.
- Control commands are applied between steps: a pause or abort waits for the running step, and one sent during the last step is never applied.
- Pre-existing, found in the walkthrough and fixed afterwards (section 6): approve and DLQ replay published before commit (a task could stay `queued`); the schedule Pause/Resume button got `403`.
- Timing on Windows: `time.monotonic` ticks about every 15.6 ms; one test allows 20 ms below a 300 ms wait. Under heavy concurrent load (two full suites at once) some Playwright tests time out (`Page.goto` 1000 ms, `net::ERR_FAILED`) and `test_failure_classes.py::test_second_attempt_adds_rows_and_api_shows_the_latest` failed once; each passes alone and the sequential full runs above are clean.

### 6. Fixes for the two pre-existing bugs (commit `bf18c29`)

- **Approve / DLQ replay published before commit.** `commit_then_publish` (`services/tasks.py`) commits the `queued` status first; a publish failure restores the previous status with `task.queue_publish_failed` and returns `503`. Reproduced by `tests/platform/test_publish_after_commit.py` (a fake bus reads the task through its own SQLite connection at publish time: before the fix it read `pending_approval` / `failed`).
- **Schedule Pause / Resume `403`.** `PATCH /v1/scheduled-tasks/{id}` now accepts `operator` for `is_active` only. Reproduced by `tests/platform/test_schedule_toggle_roles.py`.

| Check | Result |
| :--- | :--- |
| `TEST_REDIS_URL=redis://localhost:16379/0 pytest -q` | `336 passed, 5 warnings in 372.74s (0:06:12)` |
| `python -m compileall src tests worker alembic`, `git diff --check` | exit 0, no output |
| `docker compose up -d --build`, then 12 tasks created and approved back to back through the API | all 12 `completed` within 53 s; none left `queued` |
| `/operations` → **Scheduled Tasks** → **Pause**, then **Resume** (sent as `operator`) | `PATCH` `200` both times; button label `Pause` → `Resume` → `Pause`, `is_active` `true` → `false` → `true` |

---

## Pre-release v1.5.0-alpha.1 — 2026-12-08

Branch `release/v1.5.0-alpha.1` = `main` + `fix/minio-image` (Compose without the removed MinIO image) + `feat/browser-guard-core` (core library, Phase 1). Version strings: `pyproject.toml` `1.5.0a1` (PEP 440), `APP_VERSION` / Helm `version` / `appVersion` / image tag `1.5.0-alpha.1`. The Helm version check in `tests/test_v13_features.py` and the two E2E scripts now also accept `1.5.0-alpha.1`. The core API stays unstable until v1.5.0.

| Command | Result |
| :--- | :--- |
| `pytest -q` (host, Windows, Python 3.11.9) | `226 passed, 4 warnings in 289.45s (0:04:49)` |
| `python -m compileall src tests worker alembic` | exit 0 |
| `git diff --check` | no output |
| `python examples/governed_session_demo.py` | exit 0, last event `25 session.ended`; `demo-password` not in `events.jsonl` (`False`) |
| `docker compose up -d --build` | exit 0; `api`, `worker`, `postgres`, `redis`, `kafka`, `zookeeper` up; `/healthz` 200; `/readyz` `{"status":"ready"}`; `/operations` 200; OpenAPI `info.version` `1.5.0-alpha.1` |
| `docker compose exec -T api pytest -q` (Linux container, Python 3.12.16, Chromium/Firefox/WebKit installed in the image) | `226 passed, 2 warnings in 212.09s (0:03:32)` |

The container run is the first time the `browser_guard` core tests ran on Linux; all 121 passed there on the three engines. The UI walkthrough in `DOCS/manual_test.md` was not repeated for this pre-release (the platform code and `/operations` are unchanged apart from the version string).

---

## 0. `browser_guard` Core Library (Phase 1) — 2026-12-08

Host: Windows 10 Pro, Python 3.11.9, Playwright 1.62.0 (Chromium, Firefox 153.0 build `firefox-1538`, WebKit 26.5 build `webkit-2336`), pytest 9.0.3, pytest-asyncio 1.3.0. Branch `feat/browser-guard-core`. No Docker, database, Redis or Kafka running for these runs.

### Core tests on three engines
```powershell
pytest tests/core -q
```
**Output** (final run, after the review fix pass):
```text
........................................................................ [ 59%]
.................................................                        [100%]
121 passed in 254.05s (0:04:14)
```
Per engine (same code, filtered runs):

| Selection | Command | Result |
| :--- | :--- | :--- |
| Chromium-parametrised tests | `pytest tests/core -q -k chromium` | `54 passed, 67 deselected` |
| Firefox (`all_engines` tests) | `pytest tests/core -q -m all_engines -k firefox` | `14 passed, 107 deselected` |
| WebKit (`all_engines` tests) | `pytest tests/core -q -m all_engines -k webkit` | `14 passed, 107 deselected` |
| Browser-free unit tests | (remainder) | 39 |

The `all_engines` tests cover click-through, redirect and allowed navigation, redirect `Location` parser tricks, allowed redirects, DLP mask at first paint in page and iframe, live action events with real durations, redacted observations, masked field values, and pause / human action / resume.

### Whole suite (platform + core)
```powershell
pytest -q
```
**Output**:
```text
226 passed, 4 warnings in 254.27s (0:04:14)
```
**Verdict: 226 passed across 44 modules (30 platform, 14 core), 0 failed.** The 105 platform tests are unchanged and still pass; no existing test file was modified.

### Compilation, whitespace, demo
```powershell
python -m compileall src tests worker alembic   # exit code 0
git diff --check                                # exit code 0, no output
python examples/governed_session_demo.py        # exit code 0
```
Demo output (abridged): `approval requested for click #submit (rule submit-needs-approval matched) -> approved`, an observation showing `Bearer [REDACTED_TOKEN]` and `button "Order placed"`, the screenshot path, and 25 events from `1 session.started` to `25 session.ended`, including `13 navigation.blocked`, `17 approval.requested` and `18 approval.resolved`. `demo-password` does not occur in `scratch/browser_guard_demo/events.jsonl` (checked: `False`).

### Docker Compose
Docker Desktop was running (server 29.9.2), but `docker compose up -d --build` failed before any container started: `pull access denied for minio/minio, repository does not exist or may require 'docker login'`, and the Kafka/ZooKeeper image pulls were interrupted with it. **No container test result was recorded on the branch itself.** The MinIO image was replaced afterwards (section 2.1), and the merged pre-release passed in containers (section "Pre-release v1.5.0-alpha.1" above).

### Behaviour found and fixed while testing (real engine behaviour)
- Playwright does not route redirect hops again: Chromium followed a `302` from an allowed host to the disallowed host. The guard now fetches each checked navigation with redirects off and checks every `Location`.
- An aborted navigation made Chromium replace the page with `chrome-error://chromewebdata/`. Blocked navigations are now answered with `204 No Content`, which browsers cancel while keeping the current page; a popup whose first navigation is blocked does not open in Chromium.
- `Locator.aria_snapshot` prints input values in plain text, including password fields. Values of masked fields are now treated as secrets for observations and HTML artifacts.
- Firefox does not re-run init scripts when a same-origin iframe document reuses the window of its initial `about:blank` document; the DLP mask is now also installed from a window-level `DOMContentLoaded` listener.

### Final whole-branch review and fix pass
A fresh reviewer read the whole branch. Fixed, each with a test that failed first:
- **Critical:** a redirect `Location` that Python's parser and the browser read differently (`/\host`, `http://blocked\@allowed/`) let a navigation leave the allowlist on Chromium and Firefox. Locations are now resolved to a canonical absolute URL, ambiguous or malformed values are blocked, and the browser only receives the canonical URL.
- WebKit could not follow any redirect (`Cannot fulfill with redirect status`); the guard now follows the chain itself there.
- A blocked third-party iframe made `goto` raise `NavigationBlocked`; only blocked main-frame navigations of the session page do now.
- A short value (a one-letter human input, a checkbox's `on`) was replaced inside structural event fields (`verdict`, `source`); structural fields are now never rewritten, session-wide secrets need 4+ characters, and checkbox-like inputs are skipped.
- `from browser_guard import GovernedSession, SessionConfig, RulePolicy` now works; every event after `raw_page()` carries `action_level_governed: false`; malformed URLs raise `NavigationBlocked`.
Smaller review notes (human `press` keys recorded verbatim, non-string action results not redacted, healing `candidate_text`, exception `__context__`, non-atomic file vault writes and others) are left for a later change.

### Known limits
- The platform (`browser_agent`, worker, `/operations`) does not run on `browser_guard` yet (Phase 2).
- The route guard does not see Playwright API requests made through `raw_page()` (`page.request`) or WebSockets.
- On WebKit a redirected document keeps its original URL (the guard follows the redirect chain itself).
- Guard-fulfilled navigations are buffered in full, and Chromium treats a fulfilled document as a public address space, so such pages cannot reach loopback or private-network addresses (Private Network Access).
- In a Firefox same-origin iframe the mask is applied at `DOMContentLoaded` of that frame rather than before parsing.
- Playwright traces are unredacted by design and marked `unredacted: true`.

---

## Executive Summary: v1.4.2 Verification Matrix

This report documents verified automated test executions, containerized integration runs, and real Playwright browser end-to-end verifications for **BrowserAgent v1.4.2**.

### Key Deliverables Verified:
1. **Bidirectional Remote Takeover (HITL)**: Online pause, mouse coordinate click injection, keyboard text input injection, execution resumption, and intervention duration auditing.
2. **Cross-Browser Matrix Engine**: Native execution across Chromium, Firefox, and WebKit; unified matrix dispatch (`POST /v1/tasks/matrix`) and aggregated comparison reporting.
3. **Zero-Trust Dynamic DLP**: Dynamic CSS Gaussian blur masking on sensitive DOM nodes, recursive regex scrubbing of Bearer tokens and API keys, and secret sanitization across all artifacts and metadata.
4. **Multi-Cluster Scheduling Federation**: Distributed heartbeat leases, automatic leader re-election, split-brain protection, and forced failover re-election endpoints.
5. **Operations Center v1.4.2 UI**: DLP badges, Federation status badges, browser engine dropdowns, matrix dispatch buttons, HITL control toolbars, and comparison panels.

---

## 1. Host Test Results

### Automated Pytest Suite
```bash
pytest -q
```
**Output**:
```text
........................................................................ [ 68%]
.................................                                        [100%]
105 passed, 4 warnings in 7.35s
```
**Verdict: 105 passed across 20 modules (0 failures).**

### Test Module Breakdown (20 Modules):
- `tests/test_v01_operations.py`: Operations Center template rendering, artifact serialization, task listings, and audit timelines.
- `tests/test_v04_skillhub.py`: SkillHub capability registration, version contracts, and step resolution.
- `tests/test_v05_auth_rbac.py`: Local developer tokens, RBAC permission matrix, and tenant artifact boundaries.
- `tests/test_v06_reliability.py`: Idempotency keys, rate limiters, reliability stores, worker locks, and DLQ replay mechanics.
- `tests/test_v10_operations_ui.py`: Base Operations Center UI interactions and state displays.
- `tests/test_v10_auth_jwks.py`: RS256 JWKS verification logic, public key decoding, and token expiry validation.
- `tests/test_v10_artifacts_s3.py`: S3/MinIO artifact storage backend, bucket initialization, and binary content retrieval.
- `tests/test_v10_dlq_ops.py`: Dead Letter Queue single replay, bulk replay, and poisonous task quarantine isolation.
- `tests/test_v10_replay.py`: Replay-Lite normalized event timelines combining audits, steps, and artifacts.
- `tests/test_v11_tracing.py`: W3C `traceparent` parsing, Span lifecycle management, in-memory circular TraceBuffer, and trace inspector endpoints.
- `tests/test_v11_alerts_webhook.py`: 7 real-time operational reliability rules, non-blocking asynchronous webhook forwarding, and admin test dispatch.
- `tests/test_v11_visual_replay.py`: Visual Step Replay data structures, DOM summaries, thumbnail linkages, and span correlation.
- `tests/test_v11_operations_ui.py`: Operations Center UI rendering: Alert Badge, Alerting Center, Trace Inspector, and Visual Step Replay tabs.
- `tests/test_v12_scheduler.py`: 5-field Cron evaluation, distributed Redis leasing locks, anti-reentrancy concurrency policies (`skip`/`allow`), and automated task dispatching.
- `tests/test_v12_session_vault.py`: Playwright `storage_state` serialization, multi-tenant credential isolation, automated session injection, and revocation.
- `tests/test_v12_video_artifact.py`: Full-motion WebM browser screen video recording, artifact persistence, and video streaming endpoints.
- `tests/test_v12_otlp_exporter.py`: Background asynchronous Batch Span Exporter, queue overflow protection, payload formatting, and metrics.
- `tests/test_v12_apis.py`: Scheduled Tasks CRUD/Trigger, Session Vault query/revoke, Video streaming, and Kubernetes/OTLP readiness checks.
- `tests/test_v13_features.py`: KMS envelope encryption (Local/AWS/Vault), AES-256-GCM tenant AAD isolation, master key rotation, heuristic selector self-healing cascade, multi-priority queue routing (`high`/`queued`/`batch`), WebSocket live streaming, online task abort, and OIDC PKCE Code Flow SSO.
- `tests/test_v14_features.py`: Cross-browser matrix dispatch (`chromium`, `firefox`, `webkit`), bidirectional remote takeover (HITL pause, click/type injection, resume, audit tracking), Zero-Trust Dynamic DLP blur masking and token redaction, multi-cluster scheduling federation heartbeats, leader election, failover, and v1.4 API RBAC gates.
- `tests/test_v14_playwright_e2e.py`: Real headless Chromium browser end-to-end verification of `/operations` page rendering, v1.4 badges, engine selection, HITL interaction controls, and screenshot artifact generation (`tests/artifacts/v14_operations_playwright_test.png`).

### Bytecode Compilation & Whitespace Compliance:
```bash
python -m compileall src tests worker alembic
# Exit Code: 0 (All modules compiled cleanly)

git diff --check
# Exit Code: 0 (Zero whitespace or formatting conflicts)
```

---

## 2. Docker Compose Containerized Verification

```bash
docker compose up -d --build
docker compose exec -T api pytest -q
```
**Output**:
```text
105 passed, 3 warnings in 6.76s
```
**Verdict: 105 passed in containerized Linux environment.** All 7 microservices (`api`, `worker`, `postgres`, `redis`, `kafka`, `zookeeper`, `minio`) reported healthy.

### 2.1 Compose without the removed MinIO image — 2026-12-08

`minio/minio:latest` and `quay.io/minio/minio:latest` no longer allow anonymous pulls (`docker manifest inspect` → `denied: requested access to the resource is denied`), so `docker compose up` failed before any container started. The default stack now runs without MinIO (`ARTIFACT_BACKEND=local`, shared `artifacts` volume); `docker-compose.s3.yml` adds MinIO from `cgr.dev/chainguard/minio` pinned by digest, and `docker-compose.prod.yml` uses the same image.

Host: Windows 10 Pro, Docker 29.9.2, Docker Compose v5.6.1. No MinIO image was cached before the runs.

| Command | Result |
| :--- | :--- |
| `docker compose up -d --build` | exit 0; `api`, `worker`, `postgres`, `redis`, `kafka`, `zookeeper` up; `/healthz` 200, `/readyz` `{"status": "ready"}`; both `api` and `worker` logged `operations bootstrap complete` |
| `docker compose exec -T api pytest -q` (local backend) | `105 passed, 2 warnings in 12.76s` |
| Local artifact round trip (write in `worker`, read in `api`) | `LocalArtifactStore b'hello-local'` |
| `docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build` | exit 0; MinIO `RELEASE.2026-12-07T00-10-36Z` started; `api` and `worker` logged `s3 bucket ready: browser-agent` |
| `docker compose -f docker-compose.yml -f docker-compose.s3.yml exec -T api pytest -q` (s3 backend) | `105 passed, 2 warnings in 12.17s` |
| S3 artifact round trip in `api` | `S3ArtifactStore s3://browser-agent/2026/12/08/compose-check/text-abc11a5c75b0.txt 11 b'hello-minio'` |
| `docker compose --env-file .env.production.example -f docker-compose.prod.yml config -q` | exit 0 |
| `pytest -q` (host, Python 3.11.9) | `105 passed, 4 warnings in 11.79s` |
| `python -m compileall src tests worker alembic` / `git diff --check` | exit 0 / no output |

Known limits: the start-up logs still show the existing retry messages while PostgreSQL and Kafka come up (`database not ready (1/30)`, librdkafka `Connection refused`), which clear on their own. The production stack itself was not started. The pinned Chainguard digest must be refreshed by hand to get MinIO updates.

---

## 3. Real Browser End-to-End Verification (Playwright)

### Comprehensive v1.4 E2E Suite (`scripts/v14_comprehensive_browser_test.py`)
- Verified token issuance across `creator`, `approver`, `operator`, and `admin` roles.
- Confirmed Operations Readiness reports app version `1.4.2`.
- Evaluated Production Alerting Center: 7 operational reliability rules healthy.
- Confirmed Zero-Trust Dynamic DLP active status and regex rule catalogs.
- Dispatched cross-browser matrix task generating 3 engine tasks linked by a shared `matrix_id`.
- Successfully executed HITL Takeover cycle: `Pause` ➜ `Interact Click` ➜ `Resume`.
- Verified Multi-Cluster Federation topology and triggered administrative re-election.
- Spawned real Playwright Chromium browser validating live DOM elements and captured verification screenshot: `scratch/operations_v14_browser_verified.png` (421 KB).
- **Execution Status: All 9 steps completed successfully (Exit Code: 0).**

### Full Workflow Regression Suite (`scripts/comprehensive_browser_test.py`)
- Dispatched high-priority real browser task (priority=2, `example.com`, screenshot + video recording).
- Worker consumed task from Kafka and executed via Playwright Chromium.
- Automated evaluation verdict: `pass`, Score: 100.0.
- Screenshot artifact downloaded and validated (PNG Magic Bytes verified).
- Full-motion WebM video downloaded and verified (WebM/EBML Magic Bytes verified).
- Session Vault KMS envelope encryption validated with tenant AAD round-trip and one-click revocation.
- Scheduled Tasks Cron evaluation and `Run Now` immediate execution verified.
- **Execution Status: All 11 steps completed successfully (Exit Code: 0).**

---

## 4. Kubernetes & Helm Chart Packaging Verification

```bash
# Kubernetes Kustomize validation
kubectl kustomize deploy/k8s/
# Result: Valid Kubernetes API manifests generated

# Helm Chart Linting
helm lint deploy/helm/browser-agent
# Result: 0 errors, 0 warnings

# Helm Template Rendering
helm template browser-agent deploy/helm/browser-agent
# Result: Successfully rendered deployments, services, ingress, and KEDA autoscaling manifests
```

---

## Known Boundaries & Operational Notes

1. **Production Secret Configuration**: Default local keys (`APP_SECRET_KEY=change-me`, `KMS_MASTER_KEY`) must be overridden in production using secure secrets management.
2. **Deterministic Heuristics**: The selector self-healing cascade operates deterministically via DOM attribute similarity algorithms, guaranteeing predictable behavior without unconstrained vision LLM dependencies.
3. **Cross-Engine Browser Binaries**: Workers executing matrix workflows require all three browser binaries (`chromium`, `firefox`, `webkit`) installed on the host or base container.
