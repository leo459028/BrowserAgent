# Platform on `browser_guard` (Phase 2, v1.5.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The platform worker executes every task through a `browser_guard.GovernedSession`, and pause, takeover, abort and live view work with the API and the worker in separate processes.

**Architecture:** A new package `src/browser_agent/execution/` holds the adapters between the platform and the core: plan-step translation, an event sink that writes `task_steps` / `audit_logs` / `task_artifacts` rows as events arrive, an async wrapper for the existing artifact stores, a vault store over `task_artifacts`, and a control channel and live hub with an in-memory and a Redis implementation. `TaskRunner` keeps its synchronous `run(task)` entry point and drives one session with `asyncio.run`. Routes, tables, payload keys and Operations Center labels do not change; there is no Alembic migration.

**Tech Stack:** Python, FastAPI, SQLAlchemy (sync), `browser_guard` (Playwright async), `redis` (sync client), Kafka (`confluent_kafka`), pytest + pytest-asyncio.

**Spec:** `DOCS/superpowers/specs/2026-12-08-governed-session-core-design.md`, sections 9, 12 "Platform", 13, 16 and 17. Section 17 lists the decisions this plan adds.

**Branch:** `feat/platform-on-core`, cut from `main`.

## Objectives and success criteria (AGENTS.md section 1)

1. A task created with a multi-step `metadata.plan` runs that plan through `GovernedSession`; each step row has its own measured `duration_ms` and is written while the task runs.
2. A failed step ends the task as `failed` with no retry and no DLQ entry; an operator abort ends it as `aborted`.
3. With `RELIABILITY_STORE=redis`, `POST /v1/tasks/{id}/pause`, `/interact`, `/resume`, `/abort` and `WS /v1/tasks/{id}/live-stream` work with the API and the worker in separate containers.
4. A click, redirect or popup cannot leave `ALLOWLIST_DOMAINS`; an empty value blocks all navigation; `*` allows all.
5. No KMS provider falls back to a built-in key.
6. `pytest -q`, `python -m compileall src tests worker alembic` and `git diff --check` pass on the host and `docker compose exec -T api pytest -q` passes in the container.

**Verification entrypoint:** `/operations`, by the walkthrough in Task 13, plus the smoke script added to `DOCS/manual_test.md` in Task 12.

**Data flow and state changes:**
- Task status: `queued → executing → completed | review | failed | aborted`. `executing` is now committed when execution starts.
- `POST /v1/tasks`: new `422` for an invalid `metadata.plan`; task `blocked` for a plan `goto` outside the allowlist.
- `task_steps.output_data` gains `attempt`, `error_type`; `screenshot_artifact_id` is per step. `audit_logs` gains `guard.*` actions. `task_artifacts` gains type `trace`.
- `tasks.metadata` gains `reliability.attempt`; `planner.source` may be `caller`; `dlp` changes shape (Task 5).
- `GET /v1/sessions` may return `status: "invalid"` with `invalid_reason`. `/readyz` gains `checks.allowlist` and `checks.kms`.

## Global Constraints

- `browser_guard` imports nothing from `browser_agent`, `sqlalchemy`, `fastapi`, `redis`, `confluent_kafka`, `boto3`; `tests/core/test_boundary.py` stays green. The only core change is Task 1.
- Host Python is 3.11.9, CI and the image use 3.12: no PEP 695 generics, no `type` statements.
- No new table, no Alembic migration. Existing routes, payload keys and Operations Center button labels keep their names.
- Fail closed: no fallback key, no fallback plan for a caller plan, no run without a requested vault session, no action when the audit row cannot be written.
- Plans are stored and displayed in plaintext and must not carry credentials (spec 16.2). No secret-reference syntax is added.
- Self-healing threshold is `0.65` everywhere. Pause timeout is `REMOTE_TAKEOVER_TIMEOUT_SECONDS` (default 300); on expiry the session aborts.
- The worker stays a synchronous Kafka consumer and runs each task's session with `asyncio.run`.
- New tests go under `tests/platform/`. No external network in new tests: pages come from the local site fixture of `tests/core/conftest.py`.
- When a test in an existing file targets code this plan removes: retarget it to the replacement named in the task; delete it only when `tests/core` already covers the same behaviour. List every retargeted or deleted test in `DOCS/TEST_REPORT.md` (Task 13).
- Commit after every task. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- If Docker is needed, remind the owner to start Docker Desktop first.

## Review Focus

Inputs the spec implies but does not test. Each has a test in the task named.

1. **A page on a private or loopback address that fetches from its own origin.** Phase 1 recorded that Chromium treats guard-fulfilled documents as public address space. Expected: an intranet page still loads its own scripts and XHR under a session. (Task 1; a failure here stops the plan, see that task.)
2. **Abort sent before the worker picks the task up, and a stale command left behind.** Expected: the task ends `aborted` with no step run; a later DLQ replay of the same task is not paused or aborted by an old command. (Task 8)
3. **`use_session` names a revoked or undecryptable session.** Expected: the task fails before a browser starts and never runs unauthenticated. Today it runs without the session. (Task 4, Task 5)
4. **The browser dies mid-run.** Expected: treated as infrastructure (retried, then DLQ), not as a failed step. (Task 6)
5. **Redis is unreachable when an operator presses Pause or opens the live view.** Expected: `503` from the control routes instead of a false `paused: true`; the WebSocket closes cleanly. (Task 8)

## File structure

```
src/browser_agent/execution/
  __init__.py
  plan_steps.py     plan step -> ActionRequest
  steps.py          StepTracker (request id <-> step number)
  artifacts.py      AsyncArtifactStore over the sync stores
  event_sink.py     SqlAlchemyEventSink
  vault.py          AsyncKms, TaskArtifactVaultStore, PlatformSessionVault
  control.py        MemoryControlChannel, RedisControlChannel, get_control_channel
  live.py           MemoryLiveHub, RedisLiveHub, get_live_hub
  session_run.py    run_governed(): one task through one GovernedSession
src/browser_agent/runner.py        TaskRunner: database bookkeeping around run_governed
src/browser_agent/planner.py       + PlanValidationError, validate_caller_plan
src/browser_agent/crypto/kms.py    providers fail closed, Vault Transit
worker/consumer.py, worker/runner.py   attempts, lock heartbeat, poll interval
Removed: src/browser_agent/services/browser.py, services/self_healing.py,
         services/live_telemetry.py, ZeroTrustDLPService.mask_page
tests/platform/
  conftest.py       db (SQLite), seed_task, site, fake stores
  test_*.py         one file per task
```

---

## Stage 1: execution on the core

### Task 1: Core prerequisites (paused frames, private-address check)

**Files:**
- Modify: `src/browser_guard/session.py` (`SessionConfig`, `_control_check`)
- Test: `tests/core/test_control.py`, `tests/core/test_guards.py`, `tests/core/fixtures/` (one new page)

**Interfaces — Produces:** `SessionConfig.paused_frame_interval_seconds: float = 1.0`. While paused, the session publishes a frame with `meta["paused"] = True` at most once per interval, in addition to the frame after each human action. `0` disables the periodic frame.

- [ ] **Step 1: Failing tests**

```python
async def test_paused_session_publishes_frames_periodically(make_session, site):   # test_control.py
    frames, channel = RecordingFrameSink(), InProcessControlChannel()
    gs = await make_session(control=channel, frame_sink=frames, paused_frame_interval_seconds=0.2)
    await gs.goto(site.allowed + "/index.html"); before = len(frames.items)
    await channel.send(gs.session_id, ControlCommand("pause"))
    task = asyncio.ensure_future(gs.checkpoint()); await asyncio.sleep(1.0)
    await channel.send(gs.session_id, ControlCommand("resume")); await task
    paused = [m for _, m in frames.items[before:] if m["paused"]]
    assert 2 <= len(paused) <= 6

@pytest.mark.all_engines
async def test_page_on_loopback_can_fetch_from_its_own_origin(make_session, site):  # test_guards.py, Review Focus 1
    gs = await make_session(); await gs.goto(site.allowed + "/same_origin_fetch.html")
    await gs.wait_for("#fetched")            # the page sets #fetched after fetch('/index.html') and a <script src> both succeed
    assert (await gs.extract_text("#fetched")).value == "ok"
```

`RecordingFrameSink` appends `(jpeg, meta)` to `.items`; reuse the one in `test_control.py` if it exists.

- [ ] **Step 2: Run** `pytest tests/core/test_control.py tests/core/test_guards.py -q`. Expected: the first test fails (`unexpected keyword argument`). Record whether the second passes.
- [ ] **Step 3: Gate.** If `test_page_on_loopback_can_fetch_from_its_own_origin` fails on any engine, stop and report to the owner with the browser console error. Platform tasks against intranet sites would break, and the fix is a guard design change that is not in this plan.
- [ ] **Step 4: Implement** the interval in `_control_check`: track the monotonic time of the last paused frame; after each `channel.receive` that returns nothing, publish when the interval has elapsed.
- [ ] **Step 5: Run** `pytest tests/core -q`. Expected: all pass, with the 121 existing tests still among them.
- [ ] **Step 6: Commit** `feat(core): periodic live frames while paused`

### Task 2: Plan steps to action requests

**Files:**
- Create: `src/browser_agent/execution/__init__.py`, `plan_steps.py`, `steps.py`
- Modify: `src/browser_agent/planner.py`
- Test: `tests/platform/__init__.py`, `tests/platform/test_plan_steps.py`

**Interfaces — Produces:**

```python
# planner.py
class PlanValidationError(ValueError):      # .errors: list[dict] (PlannerValidationError.as_dict())
def validate_caller_plan(plan: Any) -> list[dict]   # validated steps, or raises PlanValidationError
CALLER_PLANNER_METADATA = {"version": PLANNER_VERSION, "valid": True, "source": "caller",
                           "validation_errors": [], "fallback_used": False, "fallback_source": None}

# execution/plan_steps.py
def to_action_request(step: dict) -> ActionRequest
def step_target(step: dict) -> str | None           # step.get("target") or step.get("url")

# execution/steps.py
class StepTracker:
    def bind(self, request_id: str, step_no: int, action: str) -> None
    def step_for(self, request_id: str | None) -> tuple[int, str] | None
    current: tuple[int, str] | None                  # the last bound step
```

Translation (`fallback_selectors` and `instruction`, when present on a `click`, `fill` or `press` step, are copied into `args` under the same names; the core resolver reads them there):

| Plan step | `ActionRequest` |
| :--- | :--- |
| `goto` (`url`, else `target`) | `kind="goto"`, `target=<url>` |
| `click` | `kind="click"`, `target` |
| `fill` (`value`) | `kind="fill"`, `target`, `args={"value": value}` |
| `press` (`value`) | `kind="press"`, `target`, `args={"key": value}` |
| `wait` (`ms`) | `kind="wait_for"`, `target=None`, `args={"ms": ms}` |
| `extract_text` | `kind="extract_text"`, `target` |
| `screenshot` | `kind="screenshot"`, `args={"full_page": True}` |

- [ ] **Step 1: Failing tests**

```python
def test_each_plan_action_maps_to_a_core_kind():
    assert to_action_request({"action": "wait", "ms": 250}).kind == "wait_for"
    assert to_action_request({"action": "wait", "ms": 250}).args == {"ms": 250}
    assert to_action_request({"action": "press", "target": "#q", "value": "Enter"}).args == {"key": "Enter"}
    assert to_action_request({"action": "goto", "url": "https://example.com/a"}).target == "https://example.com/a"
    r = to_action_request({"action": "click", "target": "#go", "fallback_selectors": ["#go2"], "instruction": "Go"})
    assert r.args == {"fallback_selectors": ["#go2"], "instruction": "Go"}

def test_unknown_action_raises_value_error():
    with pytest.raises(ValueError): to_action_request({"action": "eval", "target": "x"})

def test_validate_caller_plan_reports_every_error():
    with pytest.raises(PlanValidationError) as exc:
        validate_caller_plan([{"action": "goto"}, {"action": "hack"}, "x"])
    assert [e["step_no"] for e in exc.value.errors] == [1, 2, 3]
    for bad in ([], None, {"steps": []}):
        with pytest.raises(PlanValidationError): validate_caller_plan(bad)

def test_validate_caller_plan_returns_steps_unchanged():
    plan = [{"action": "goto", "url": "https://example.com"}, {"action": "screenshot"}]
    assert validate_caller_plan(plan) == plan

def test_step_tracker_remembers_the_current_step():
    t = StepTracker(); t.bind("r1", 1, "goto"); t.bind("r2", 2, "click")
    assert t.step_for("r1") == (1, "goto") and t.step_for(None) is None and t.current == (2, "click")
```

- [ ] **Step 2: Run** `pytest tests/platform/test_plan_steps.py -q`. Expected: import errors.
- [ ] **Step 3: Implement.** `validate_caller_plan` wraps `validate_plan_output({"steps": plan})`.
- [ ] **Step 4: Run** the same command. Expected: 5 passed.
- [ ] **Step 5: Commit** `feat(platform): translate plan steps to governed actions`

### Task 3: Artifact store adapter and SQLAlchemy event sink

**Files:**
- Create: `src/browser_agent/execution/artifacts.py`, `event_sink.py`
- Modify: `src/browser_agent/services/tasks.py`
- Test: `tests/platform/conftest.py`, `tests/platform/test_event_sink.py`

**Interfaces — Consumes:** `StepTracker` (Task 2); core `SessionEvent`, `StoredArtifact`, and the event payload contract in the Phase 1 plan (section "Event payload contract").

**Interfaces — Produces:**

```python
# execution/artifacts.py
class AsyncArtifactStore:                       # implements browser_guard.ports.ArtifactStore
    def __init__(self, store: browser_agent.storage.ArtifactStore)
    backend: str                                # store.backend
    async def write(self, session_id, artifact_type, data, *, suffix="", content_type=..., metadata=None) -> StoredArtifact
    async def read(self, uri: str) -> bytes
# write runs store.write_bytes in asyncio.to_thread; the returned metadata is {**stored.metadata, **(metadata or {})}.

# execution/event_sink.py
class SqlAlchemyEventSink:                      # implements browser_guard.ports.EventSink
    def __init__(self, session_factory, *, task_id: uuid.UUID, tenant_id: uuid.UUID, actor: str,
                 correlation_id: str | None, attempt: int, tracker: StepTracker,
                 step_ids: dict[int, uuid.UUID], backend: str, trace_context: dict | None = None)
    async def emit(self, event: SessionEvent) -> None
    def note_step(self, step_no: int, extra: dict) -> None    # merges into the step's output_data, commits
    def close(self) -> None
    observations: list[dict]      # one per finished step: step_no, action, target, duration_ms, + value / error / self_healed
    interventions: list[dict]     # one per control.resumed: operator, duration_seconds, resumed_at
    healed: list[dict]            # action.healed payloads with step_no
    human_actions: int
    last_error: dict | None       # {"type", "message", "step_no"} from the last action.failed / deny / navigation.blocked
    artifact_ids: dict[str, str]  # uri -> task_artifacts.id

# services/tasks.py
def latest_attempt_steps(steps) -> list         # rows whose output_data.attempt (default 1) is the highest, by step_no
```

The sink owns one database session from `session_factory`, calls it synchronously inside `emit`, and commits after every event. Any database error propagates (the core turns it into `AuditUnavailable`).

| Event | Rows written |
| :--- | :--- |
| every event except `artifact.written` | `audit_logs`: action `guard.<type>`, entity `task` / task id, payload = event payload + `seq`, `session_id`, `attempt`, `step_no` (when the request id is bound), `correlation_id` |
| `action.requested` (bound) | step: `status="running"`, `started_at`, `output_data` = `{attempt, span_id}` |
| `action.completed` | step: `status="completed"`, `completed_at`, `output_data` += `duration_ms`, `value`, `self_healed` / `self_healing` when `healed`, `screenshot_artifact_id` when `artifact_uri` is in `artifact_ids`; one span `browser.step:<action>` recorded in the trace buffer |
| `action.failed` | step: `status="failed"`, `error_message`, `completed_at`, `output_data` += `duration_ms`, `error`, `error_type`; span with status `error` |
| `action.decided` with `verdict="deny"`; `navigation.blocked` carrying a bound `request_id` | step: `status="failed"`, `error_message` = the reason or blocked URL |
| `artifact.written`, type other than `storage_state` | `task_artifacts` row (`step_id` = the current step for `screenshot`); metadata `content_type`, `media_type`, `size_bytes`, `backend`, `retention` `{"policy": "default", "expires_at": None}`, `unredacted`, `redaction` `{"status": "applied", "strategy": "browser_guard"}` or, when `unredacted`, `{"status": "not_applied", "strategy": "none"}`; audit `task.artifact_written` with today's keys plus `seq`, `attempt`, `unredacted` |
| `artifact.written`, type `storage_state` | audit `task.artifact_written` only (the vault store writes the row, Task 4) |

`tests/platform/conftest.py` provides: `db` (a `sessionmaker` on `create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})` with tables `tenants`, `users`, `scheduled_tasks`, `tasks`, `task_steps`, `task_artifacts`, `evaluations`, `audit_logs` created from `Base.metadata`); `seed_task(db, *, metadata=None, status="queued", plan=None) -> uuid.UUID` (inserts a task for tenant `00000000-0000-0000-0000-000000000001`); `site` (the local site fixture of `tests/core/conftest.py`: import it, or if the import path does not resolve under this repository's pytest configuration, move the fixture into a module both conftests import, unchanged); `event(type, payload, seq=1)` building a `SessionEvent`.

- [ ] **Step 1: Failing tests** (`test_event_sink.py`; `make_sink(db, task_id, steps=2)` creates the step rows and returns `(sink, tracker)`)

```python
async def test_completed_action_updates_its_step_row_as_it_happens(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db)); tracker.bind("r1", 1, "goto")
    await sink.emit(event("action.requested", {"request": {"id": "r1", "kind": "goto"}}))
    assert step(db, 1).status == "running" and step(db, 1).started_at is not None
    await sink.emit(event("action.completed", {"request_id": "r1", "kind": "goto", "duration_ms": 41.5,
                                                 "value": 200, "artifact_uri": None, "healed": None}, seq=2))
    row = step(db, 1)
    assert row.status == "completed" and row.output_data["duration_ms"] == 41.5 and row.output_data["attempt"] == 1
    assert step(db, 2).status == "created"
    assert [a.action for a in audits(db)] == ["guard.action.requested", "guard.action.completed"]
    assert audits(db)[1].payload["seq"] == 2 and audits(db)[1].payload["step_no"] == 1

async def test_failed_action_marks_only_its_step_and_sets_last_error(db, seed_task): ...
    # action.failed for r2 -> step 2 failed, error_message set, sink.last_error == {"type": "TimeoutError", "message": ..., "step_no": 2}

async def test_screenshot_artifact_links_to_its_own_step(db, seed_task):
    # artifact.written(screenshot, uri=U) then action.completed(artifact_uri=U) for step 2
    assert step(db, 2).output_data["screenshot_artifact_id"] == sink.artifact_ids[U]
    assert "screenshot_artifact_id" not in step(db, 1).output_data
    assert artifact(db, U).metadata_["redaction"] == {"status": "applied", "strategy": "browser_guard"}

async def test_trace_artifact_is_stored_as_unredacted(db, seed_task): ...
    # metadata_["unredacted"] is True, redaction.status == "not_applied"

async def test_storage_state_event_writes_no_artifact_row(db, seed_task): ...

async def test_resume_and_human_action_are_collected(db, seed_task): ...
    # control.resumed -> sink.interventions[0]["duration_seconds"]; human.action -> sink.human_actions == 1

async def test_database_error_propagates(db, seed_task):
    sink, _ = make_sink(db, seed_task(db)); sink._session.commit = raising(OperationalError)
    with pytest.raises(Exception): await sink.emit(event("session.started", {}))

def test_latest_attempt_steps_hides_earlier_attempts():
    rows = [S(step_no=1, output_data={"attempt": 1}), S(step_no=1, output_data={"attempt": 2}), S(step_no=2, output_data={"attempt": 2})]
    assert [(r.step_no, r.output_data["attempt"]) for r in latest_attempt_steps(rows)] == [(1, 2), (2, 2)]
    assert latest_attempt_steps([S(step_no=1, output_data={})])[0].step_no == 1

async def test_async_artifact_store_round_trip(tmp_path):
    store = AsyncArtifactStore(LocalArtifactStore(tmp_path))
    a = await store.write("task-1", "html", b"<p>x</p>", suffix=".html", content_type="text/html", metadata={"unredacted": False})
    assert a.metadata["backend"] == "local" and a.metadata["unredacted"] is False and await store.read(a.uri) == b"<p>x</p>"
```

- [ ] **Step 2: Run** `pytest tests/platform/test_event_sink.py -q`. Expected: import errors.
- [ ] **Step 3: Implement** the two modules and `latest_attempt_steps`.
- [ ] **Step 4: Run** the same command. Expected: 9 passed.
- [ ] **Step 5: Commit** `feat(platform): live event sink and async artifact store`

### Task 4: Session vault on `task_artifacts`

**Files:**
- Create: `src/browser_agent/execution/vault.py`
- Test: `tests/platform/test_vault_adapter.py`

**Interfaces — Consumes:** `browser_agent.crypto.kms.KmsProvider` (sync, existing), core `SessionVault`, `encrypt_payload`, `VaultError`.

**Interfaces — Produces:**

```python
class AsyncKms:                                  # implements browser_guard.ports.KmsProvider
    def __init__(self, provider: KmsProvider)    # name = provider.provider_name; calls run in asyncio.to_thread
class TaskArtifactVaultStore:                    # implements browser_guard.ports.VaultStore
    def __init__(self, session_factory, store: browser_agent.storage.ArtifactStore, *, tenant_id: uuid.UUID, task_id: uuid.UUID)
    async def get(self, scope, name) -> tuple[bytes, dict] | None
    async def put(self, scope, name, blob, meta) -> None
    async def delete(self, scope, name) -> bool
class PlatformSessionVault(SessionVault):        # save_state also stores cookies_count in the metadata
def build_session_vault(session_factory, store, settings, *, tenant_id, task_id) -> PlatformSessionVault
```

- `get`: the newest `storage_state` artifact of the tenant whose `metadata.session_name == name`. Returns `None` when there is none or when `metadata.status == "revoked"`. `scope` must equal `str(tenant_id)`, otherwise `ValueError`.
- `put`: writes the blob through the sync store (type `storage_state`, suffix `.enc`), inserts the `task_artifacts` row for `task_id` with metadata `{**stored.metadata, **meta, "session_name": name}`, commits.
- `delete`: marks every matching artifact `status = "revoked"` (the behaviour of `DELETE /v1/sessions/{name}` today).
- `PlatformSessionVault.save_state` builds the payload with `encrypt_payload` and passes `{**meta, "cookies_count": len(storage_state.get("cookies", []))}` to `store.put`.
- `build_session_vault`: `scope=str(tenant_id)`, `key_id=settings.kms_key_id`, `kms=AsyncKms(get_kms_provider(settings))`.

- [ ] **Step 1: Failing tests**

```python
async def test_save_then_load_round_trip_and_row_shape(db, seed_task, tmp_path, settings32):
    vault = build_session_vault(db, LocalArtifactStore(tmp_path), settings32, tenant_id=TENANT, task_id=seed_task(db))
    await vault.save_state("portal", {"cookies": [{"name": "sid", "value": "v"}], "origins": []})
    row = storage_rows(db)[0]
    assert row.metadata_["session_name"] == "portal" and row.metadata_["cookies_count"] == 1
    assert row.metadata_["encryption"]["kms_provider"] == "local"
    assert (await vault.load_state("portal"))["cookies"][0]["name"] == "sid"

async def test_session_written_by_the_old_platform_code_still_loads(db, seed_task, tmp_path, settings32):
    # encrypt with browser_agent.crypto.kms.encrypt_session_vault_payload(payload, tenant_id=str(TENANT)),
    # insert the artifact row by hand, then vault.load_state(name) returns the payload

async def test_revoked_session_is_not_found(db, seed_task, tmp_path, settings32):              # Review Focus 3
    ...; await vault.revoke("portal")
    with pytest.raises(VaultError): await vault.load_state("portal")

async def test_other_tenant_cannot_load(db, seed_task, tmp_path, settings32): ...               # VaultError
async def test_unencrypted_legacy_artifact_is_rejected(db, seed_task, tmp_path, settings32): ... # VaultError
```

`settings32` is a `SimpleNamespace(kms_provider="local", kms_master_key="0123456789abcdef0123456789abcdef", kms_key_id="local-kek-v1", ...)`.

- [ ] **Step 2: Run** `pytest tests/platform/test_vault_adapter.py -q`. Expected: import errors.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: 5 passed.
- [ ] **Step 5: Commit** `feat(platform): session vault store over task artifacts`

### Task 5: `TaskRunner` on `GovernedSession`

**Files:**
- Create: `src/browser_agent/execution/session_run.py`
- Rewrite: `src/browser_agent/runner.py`
- Modify: `worker/runner.py`, `src/browser_agent/config.py` (`self_healing_threshold: float = 0.65`), `src/browser_agent/services/dlp.py` (remove `mask_page`), `src/browser_agent/api.py` (`serialize_task` and `steps_visual` use `latest_attempt_steps`; timeline step entries gain `attempt`), `.env.example`
- Delete: `src/browser_agent/services/browser.py`, `src/browser_agent/services/self_healing.py`
- Test: `tests/platform/test_task_runner.py`; retarget tests in `tests/test_v13_features.py` / `tests/test_v14_features.py` that import the deleted modules

**Interfaces — Consumes:** Tasks 2, 3, 4; `build_artifact_store` (existing); core `GovernedSession`, `SessionConfig`, `LocalBrowserProvider`, `HeuristicLocatorResolver`, `Redactor`, `DEFAULT_MASK_SELECTORS`.

**Interfaces — Produces:**

```python
# execution/session_run.py
@dataclass
class RunOutcome:
    status: Literal["ok", "failed", "aborted"]
    final_url: str | None = None
    title: str | None = None
    html: str = ""
    error: dict | None = None          # {"type", "message", "step_no"}
    abort_reason: str | None = None

async def run_governed(*, config: SessionConfig, plan: list[dict], start_url: str | None,
                       save_session_as: str | None, sink: SqlAlchemyEventSink, tracker: StepTracker) -> RunOutcome

# runner.py
class TaskRunner:
    def __init__(self, session, artifact_base_path, headless, allowed_domains, timeout_seconds=120,
                 worker_actor="worker", record_video=True, *, session_factory=None, settings=None,
                 control=None, frame_sink=None, attempt=1)
    def run(self, task: models.Task) -> dict       # returns task.metadata_
```

`run_governed` in this task handles the success path only; Task 6 adds failure handling. Order inside the session: `goto(start_url)` when set and the first plan step is not a `goto` of the same URL (not a step row; no request id bound); then for each step `tracker.bind(request.id, step_no, action)`, `gs.act(request)`, `sink.note_step(step_no, {"dom_summary": f"URL: {gs.state.url}", "browser_engine": engine})`; then `capture_html()`, `observe()` for the title, the HTML read back from the store for the evaluator, and `gs.vault.save(save_session_as)` when set.

`TaskRunner.run` in order: build the plan (as today; Task 9 adds caller plans), resolve skills and write the `task.plan_fallback_used` / `task.skill_resolution` audits (as today); set status `executing`, `started_at`, `metadata.reliability.attempt`; insert this attempt's step rows with `output_data={"attempt": attempt}`; **commit**; build the config; `asyncio.run(run_governed(...))`; then, on `ok`, write the `Evaluation`, the audits `task.self_healed` (when `sink.healed`), `task.human_intervened` (when `sink.interventions` or `sink.human_actions`), `task.evaluated`, and `task.completed` or `task.review_required`, and the final metadata keys of today (`browser_engine`, `matrix_id`, `human_intervened`, `dlp_masked`, `browser_result`, `evaluation`, `video_artifact_id`, `self_healing`, `remote_takeover`, `dlp`).

`SessionConfig` values:

| Field | Value |
| :--- | :--- |
| `allow_domains` | `sorted(allowed_domains)` |
| `session_id` | `str(task.id)` |
| `labels` | `{"task_id", "tenant_id", "attempt"}` as strings |
| `browser` | `LocalBrowserProvider(engine, headless)`; engine from `metadata.browser_engine`, else `task.browser_engine`, else `chromium` |
| `action_timeout_seconds` | `timeout_seconds` |
| `record_video` | `metadata.record_video`, default the constructor's `record_video` |
| `record_trace` | `bool(metadata.record_trace)`, default `False` |
| `resolver` | `HeuristicLocatorResolver(settings.self_healing_threshold)` when `settings.self_healing_enabled`, else `None` |
| `mask_selectors` | `DEFAULT_MASK_SELECTORS` when `dlp_enabled and dlp_mask_passwords`, else `()` |
| `redactor` | `Redactor(enabled=dlp_enabled and dlp_redact_tokens)` |
| `vault`, `use_session` | `build_session_vault(...)`; `metadata.use_session` |
| `pause_timeout_seconds` | `settings.remote_takeover_timeout_seconds` |
| `control`, `frame_sink` | the constructor's values (wired in Task 8) |
| `max_actions`, `max_duration_seconds` | `None` |
| `policy`, `approval_gate`, `on_heal` | core defaults (allow; deny approvals; `allow`) |

`task.dlp_masked = bool(mask_selectors)`. `metadata.dlp = {"enabled", "mask": "context_init_script", "mask_selectors_count", "redact_tokens"}`. `browser_result.observations = sink.observations`.

`worker/runner.py`: `run_task(task_id, *, mark_failed_on_error=True, attempt=1)` passes `session_factory=get_session_factory()`, `settings` and `attempt` to `TaskRunner`.

- [ ] **Step 1: Failing tests** (`test_task_runner.py`; `run(db, task_id, site, **kw)` builds a `TaskRunner` with `allowed_domains=set(site.allow_domains)`, `headless=True`, `record_video=False`, `session_factory=db`, a temp artifact path and `settings32`, and runs the task)

```python
def test_multi_step_plan_runs_with_real_per_step_durations(db, seed_task, site, monkeypatch):
    plan = [{"action": "goto", "url": site.allowed + "/index.html"}, {"action": "fill", "target": "#user", "value": "alice"},
            {"action": "wait", "ms": 300}, {"action": "extract_text", "target": "h1"}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan); use_plan(monkeypatch, plan)          # stubs HeuristicPlanner.plan to return this plan
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed" and [s.status for s in steps] == ["completed"] * 5
    durations = [s.output_data["duration_ms"] for s in steps]
    assert len(set(durations)) > 1 and durations[2] >= 300
    assert steps[4].output_data["screenshot_artifact_id"] and "screenshot_artifact_id" not in steps[0].output_data
    assert {a.artifact_type for a in task.artifacts} == {"screenshot", "html"}
    assert task.metadata_["browser_result"]["final_url"].endswith("/index.html")
    assert task.metadata_["reliability"]["attempt"] == 1

def test_executing_status_is_committed_before_the_browser_starts(db, seed_task, site, monkeypatch):
    # replace run_governed with a coroutine that reads the task through a second db() session and records its status
    assert seen == ["executing"]

def test_click_that_leaves_the_allowlist_is_blocked(db, seed_task, site, monkeypatch):
    # plan: goto allowed/index.html, click the link to site.blocked -> audit guard.navigation.blocked exists
    # and browser_result.final_url is still on the allowed host

def test_revoked_use_session_never_starts_a_browser(db, seed_task, site, monkeypatch):          # Review Focus 3
    # metadata.use_session names a revoked session; LocalBrowserProvider.acquire is patched to fail the test if called
    # (the task's final status is asserted in Task 6; here: acquire not called, VaultError raised by run)

def test_self_healing_uses_the_configured_threshold(db, seed_task, site, monkeypatch):
    # healed.html fixture: plan target is stale -> step output_data["self_healed"] is True, audit task.self_healed written

def test_firefox_task_runs_on_firefox(db, seed_task, site, monkeypatch): ...   # task.browser_engine == "firefox", status completed
```

- [ ] **Step 2: Run** `pytest tests/platform/test_task_runner.py -q`. Expected: failures.
- [ ] **Step 3: Implement** `session_run.py` and the new `runner.py`; delete the two service modules and `mask_page`; apply the API and config edits.
- [ ] **Step 4: Retarget** the tests that import `services.browser` or `services.self_healing`: engine-scoring tests move to `browser_guard.healing.HeuristicLocatorResolver` unless `tests/core/test_healing.py` already has the case.
- [ ] **Step 5: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 6: Commit** `feat(platform): run tasks through GovernedSession`

### Task 6: Failure classes, attempts, lock heartbeat

**Files:**
- Modify: `src/browser_agent/execution/session_run.py`, `src/browser_agent/runner.py`, `worker/consumer.py`, `src/browser_agent/reliability.py`, `src/browser_agent/kafka.py`, `src/browser_agent/config.py`, `.env.example`, `docker-compose.yml`, `docker-compose.prod.yml`, `deploy/helm/browser-agent/values.yaml` and the worker template that renders its environment
- Test: `tests/platform/test_failure_classes.py`, `tests/test_worker_runner.py`, `tests/test_v06_reliability.py`

**Interfaces — Produces:**

```python
# reliability.py (both stores)
def extend_lock(self, key: str, owner: str, ttl_seconds: int) -> bool     # False when the lock is not held by owner
# kafka.py
def consumer(self, group_id: str, topics: list[str], max_poll_interval_ms: int | None = None)
# config.py
worker_max_poll_interval_seconds: int = 1800      # WORKER_MAX_POLL_INTERVAL_SECONDS
# worker/consumer.py
run_task(task_id, mark_failed_on_error=False, attempt=attempt)   # called this way by _run_task_with_retries
```

`run_governed` outcome rules (spec section 9, "Failure handling and retries"):

| Raised inside the session | Result |
| :--- | :--- |
| `SessionAborted` (operator abort, pause timeout) | `RunOutcome("aborted", abort_reason=exc.reason)` |
| `ActionFailed` whose recorded `error_type` (`sink.last_error["type"]`) is `TargetClosedError`; `AuditUnavailable`; any exception that is not a `GuardError` | re-raised (infrastructure: the consumer retries, then DLQ) |
| any other `GuardError` (`ActionFailed`, `PolicyDenied`, `ApprovalDenied`, `NavigationBlocked`, `BudgetExceeded`, `VaultError`, unknown action kind) | `RunOutcome("failed", error=sink.last_error or {"type": type(exc).__name__, "message": str(exc), "step_no": None})` |

Before a deterministic failure leaves the `async with`, `run_governed` tries `gs.capture_html()` once and ignores a `GuardError` from it; the exception is then re-raised so the session ends with status `error` or `aborted`, and is converted to a `RunOutcome` outside the `async with`.

`TaskRunner.run` on `failed`: `Evaluation(score=0, verdict="fail", checks=[{"check": "execution_completed", "passed": False, "error_type": ..., "step_no": ...}])`, audit `task.evaluated`, then `mark_task_failed` with an exception carrying the message (status `failed`, audit `task.failed`, `metadata.error`), commit, return normally. On `aborted`: status `aborted`, `metadata.aborted = True`, `metadata.abort_reason`, audit `task.aborted`, commit, return normally. Steps that never ran keep status `created`. Infrastructure errors propagate; the step rows and audits already committed stay.

`worker/consumer.py`: pass `attempt`; hold the task lock with a heartbeat thread that calls `extend_lock` every `max(task_lock_ttl_seconds / 3, 1)` seconds while the attempts run (skip the heartbeat when the store has no `extend_lock`); create the consumer with `max_poll_interval_ms=settings.worker_max_poll_interval_seconds * 1000`. The retry loop and DLQ code are otherwise unchanged.

- [ ] **Step 1: Failing tests**

```python
def test_failed_step_stops_the_run_and_fails_the_task(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "click", "target": "#does-not-exist"}, {"action": "screenshot"}]
    ...; run(db, task_id, site, timeout_seconds=2)                      # returns, does not raise
    task, steps = load(db, task_id)
    assert task.status == "failed" and [s.status for s in steps] == ["completed", "failed", "created"]
    assert task.metadata_["error"]["type"] and evaluation(db, task_id).verdict == "fail"
    assert "html" in {a.artifact_type for a in task.artifacts}

def test_goto_outside_allowlist_fails_without_raising(db, seed_task, site, monkeypatch): ...   # status failed, steps[0].error_message has the URL
def test_revoked_use_session_fails_the_task(db, seed_task, site, monkeypatch): ...             # status failed, no step ran
def test_pause_timeout_ends_as_aborted(db, seed_task, site, monkeypatch): ...                  # control pre-loaded with pause, timeout 1 s -> status aborted, abort_reason "pause_timeout"

def test_browser_death_is_infrastructure(db, seed_task, site, monkeypatch):                    # Review Focus 4
    # a custom step closes the browser under the session (register an executor in a patched run_governed, or kill via raw page)
    with pytest.raises(Exception): run(db, task_id, site)
    assert load(db, task_id)[0].status == "executing"

def test_audit_sink_failure_is_infrastructure(db, seed_task, site, monkeypatch): ...           # sink commit raises -> run raises, no later step ran

def test_second_attempt_adds_rows_and_api_shows_the_latest(db, seed_task, site, monkeypatch):
    # attempt 1 raises after step 1 (patched), attempt 2 succeeds
    assert len(all_steps(db, task_id)) == 2 * len(plan)
    assert {s.output_data["attempt"] for s in latest_attempt_steps(all_steps(db, task_id))} == {2}

def test_deterministic_failure_is_not_retried_or_sent_to_dlq(monkeypatch):                    # worker/consumer level
    # run_task fake returns normally once -> attempts == 1, mark_task_failed_by_id and _publish_dlq_event not called

def test_lock_is_extended_while_a_task_runs(monkeypatch): ...     # MemoryReliabilityStore, ttl 1 s, run_task sleeps 2.5 s -> a second acquire_lock during the run returns False
def test_extend_lock_requires_the_owner(): ...                    # both stores' contract on MemoryReliabilityStore
```

- [ ] **Step 2: Run** `pytest tests/platform/test_failure_classes.py -q`. Expected: failures.
- [ ] **Step 3: Implement.** Confirm the type name Playwright 1.62 reports for a closed browser with the browser-death test; if it is not `TargetClosedError`, use the name the test shows and say so in the commit message.
- [ ] **Step 4: Update** the `run_task` fakes in `tests/test_worker_runner.py` and `tests/test_v06_reliability.py` to accept `attempt`.
- [ ] **Step 5: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 6: Commit** `feat(worker): terminal step failures, attempts and lock renewal`

---

## Stage 2: control and live view across processes

### Task 7: Control channel and live hub

**Files:**
- Create: `src/browser_agent/execution/control.py`, `live.py`
- Test: `tests/platform/test_control_live_memory.py`, `tests/platform/test_control_live_redis.py`

**Interfaces — Produces:**

```python
# control.py
class ControlUnavailable(RuntimeError)
class MemoryControlChannel:      # thread-safe; one per process (module singleton)
class RedisControlChannel:       # __init__(self, redis_url: str)
# both:
    def send(self, task_id: str, command: ControlCommand) -> None          # API side, sync
    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]   # core ControlChannel port
    def clear(self, task_id: str) -> None
def get_control_channel(settings)    # Redis when settings.reliability_store == "redis", else the memory singleton

# live.py
class MemoryLiveHub / class RedisLiveHub(redis_url):
    async def publish(self, session_id: str, jpeg: bytes, meta: dict) -> None   # core FrameSink port (worker)
    def publish_event(self, task_id: str, payload: dict) -> None               # API side, sync
    def latest_frame(self, task_id: str) -> dict | None
    async def subscribe(self, task_id: str) -> AsyncIterator[dict]             # first item is the latest frame when one exists
    tracker: StepTracker | None                                                 # set by the runner per task
def get_live_hub(settings)
```

- Redis keys: list `ba:control:{task_id}` (JSON commands, `RPUSH` + `EXPIRE 3600`); pub/sub channel `ba:live:{task_id}`; string `ba:live:latest:{task_id}` (`SET ... EX 600`).
- Redis calls use the sync client. `receive` and `publish` run them in `asyncio.to_thread`. `receive` with `timeout <= 0` drains with `LPOP` only and never calls `BLPOP` (a zero timeout blocks forever); otherwise one `BLPOP` with the timeout, then a drain. `subscribe` polls `pubsub.get_message(timeout=1.0)` in a thread.
- A Redis error in `send`, `publish_event` or `latest_frame` raises `ControlUnavailable`. A Redis error in `publish` is logged and swallowed (a frame is not worth failing an action).
- Frame payload, same keys as today: `{"type": "frame", "task_id", "timestamp", "step_no", "action", "url", "data": "data:image/jpeg;base64,...", "paused"}`. `step_no` / `action` come from `tracker.step_for(meta["request_id"])`; for a paused frame, `tracker.current`'s step number and `action="human_takeover"`.
- `MemoryControlChannel.receive` polls its list in slices of at most 0.05 s, so `send` from another thread is seen.

- [ ] **Step 1: Failing tests**

```python
# test_control_live_memory.py
async def test_commands_arrive_in_order_and_are_drained_once(): ...
async def test_send_from_another_thread_wakes_receive(): ...            # threading.Timer(0.1, send); receive(timeout=1) returns it in < 0.5 s
async def test_receive_with_zero_timeout_returns_immediately(): ...
async def test_clear_drops_pending_commands(): ...
async def test_frame_payload_has_the_ui_keys_and_step_number(): ...     # tracker.bind("r1", 3, "click"); publish(meta request_id r1) -> step_no 3, action "click"
async def test_paused_frame_is_labelled_human_takeover(): ...
async def test_subscriber_gets_the_latest_frame_first_then_events(): ...

# test_control_live_redis.py -- module skipped unless TEST_REDIS_URL is set
# the same seven cases against the Redis classes, plus:
async def test_command_keys_expire(): ...                                # TTL of ba:control:{id} is in (0, 3600]
async def test_unreachable_redis_raises_control_unavailable(): ...       # redis://127.0.0.1:1/0 -> send raises ControlUnavailable

def test_pause_sent_from_this_process_is_seen_by_a_session_in_another(site, tmp_path):   # spec section 12
    # start `python -m tests.platform.redis_session_child <task_id> <url> <redis_url>` (a GovernedSession with
    # RedisControlChannel and a JSON Lines event sink at tmp_path, running three wait steps of 1 s),
    # send pause, then a human "press", then resume through RedisControlChannel.send from this process;
    # the child's event file contains control.paused, human.action, control.resumed in that order and it exits 0
```

- [ ] **Step 2: Run** `pytest tests/platform/test_control_live_memory.py -q`. Expected: import errors.
- [ ] **Step 3: Implement** both modules and `tests/platform/redis_session_child.py`.
- [ ] **Step 4: Run** the memory tests (7 passed), then, with the Compose Redis up, `$env:TEST_REDIS_URL = 'redis://localhost:16379/0'; pytest tests/platform/test_control_live_redis.py -q` (10 passed).
- [ ] **Step 5: Commit** `feat(platform): control channel and live hub for memory and Redis`

### Task 8: Wire the API routes and the worker; remove the in-process broadcaster

**Files:**
- Modify: `src/browser_agent/api.py` (`live-frame`, `abort`, `live-stream`, `interact`, `pause`, `resume`), `src/browser_agent/runner.py`, `worker/runner.py`, `docker-compose.yml` (`TEST_REDIS_URL: redis://redis:6379/0` on the `api` service)
- Delete: `src/browser_agent/services/live_telemetry.py`
- Test: `tests/platform/test_control_routes.py`; retarget broadcaster tests in `tests/test_v13_features.py`, `tests/test_v14_features.py`

**Interfaces — Consumes:** Task 7; `ControlCommand` from the core.

Route behaviour (status codes, response bodies, RBAC and the API-side audits stay as they are):

| Route | Sends |
| :--- | :--- |
| `POST /pause` | `ControlCommand("pause", {"reason": req.reason}, operator=actor.email)`; `publish_event` `{"type": "takeover_state", "paused": True, "operator", "reason", ...}` |
| `POST /interact` | `ControlCommand("human_action", req.model_dump(), operator=actor.email)` |
| `POST /resume` | `ControlCommand("resume", {}, operator=actor.email)`; `publish_event` `takeover_state` with `paused: False` |
| `POST /abort` | `ControlCommand("abort", {"reason": f"Aborted by {actor.email}"}, operator=actor.email)`; `publish_event` `{"type": "aborted", ...}` |
| `GET /live-frame` | `hub.latest_frame(task_id)` |
| `WS /live-stream` | forwards `hub.subscribe(task_id)`; closes after an `aborted` payload |

`ControlUnavailable` in any of the five HTTP routes becomes `503` with detail `control channel unavailable`; in the WebSocket it closes the socket with code `1011`.

Worker: `run_task` passes `control=get_control_channel(settings)` when `settings.remote_takeover_enabled`, and `frame_sink=get_live_hub(settings)` when `settings.live_broadcast_enabled`. `TaskRunner.run` sets `hub.tracker` before the session and calls `control.clear(str(task.id))` in a `finally` after it.

- [ ] **Step 1: Failing tests** (`TestClient`, memory mode, fake DB session as in `tests/test_v14_features.py`)

```python
def test_pause_interact_resume_abort_enqueue_commands_in_order(client, memory_channel, task): ...
    # the four POSTs -> [c.type for c in drain(memory_channel, task.id)] == ["pause", "human_action", "resume", "abort"]
    # and the human_action payload equals the request body; operator is the caller's email
def test_live_frame_returns_the_hub_frame(client, memory_hub, task): ...
def test_websocket_receives_frames_and_closes_on_aborted(client, memory_hub, task): ...
def test_control_routes_return_503_when_the_channel_is_down(client, monkeypatch, task):       # Review Focus 5
    # get_control_channel returns a channel whose send raises ControlUnavailable -> each of the four POSTs is 503
def test_websocket_closes_when_the_hub_is_down(client, monkeypatch, task): ...                 # Review Focus 5

# in tests/platform/test_task_runner.py
def test_abort_sent_before_start_ends_aborted_with_no_step_run(db, seed_task, site, monkeypatch):   # Review Focus 2
    channel = MemoryControlChannel(); channel.send(str(task_id), ControlCommand("abort", {"reason": "early"}))
    run(db, task_id, site, control=channel)
    task, steps = load(db, task_id)
    assert task.status == "aborted" and task.metadata_["abort_reason"] == "early" and all(s.status == "created" for s in steps)

def test_channel_is_cleared_when_the_session_ends(db, seed_task, site, monkeypatch):               # Review Focus 2
    # a pause sent after the last step (from a patched hook) is gone after run(): receive(timeout=0) == []

def test_operator_pause_click_resume_is_recorded(db, seed_task, site, monkeypatch):
    # a thread sends pause at 0.2 s, a click at coordinates of #next, resume at 1.0 s, while the plan waits 2 s
    assert task.human_intervened and task.metadata_["remote_takeover"]["interventions"][0]["operator"] == "op@example.com"
    assert "guard.human.action" in audit_actions(db, task_id)
```

- [ ] **Step 2: Run** the two files. Expected: failures.
- [ ] **Step 3: Implement**; delete `live_telemetry.py`.
- [ ] **Step 4: Retarget** the broadcaster tests: publish / subscribe / latest-frame cases to `MemoryLiveHub`; pause / queue-action / abort cases to `MemoryControlChannel`.
- [ ] **Step 5: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 6: Commit** `feat(api): pause, takeover, abort and live view through the control channel`

---

## Stage 3: contract changes

### Task 9: Caller-supplied plans

**Files:**
- Modify: `src/browser_agent/orchestrator.py`, `src/browser_agent/policy.py`, `src/browser_agent/api.py` (`POST /v1/tasks`, `POST /v1/tasks/matrix`, `POST /v1/scheduled-tasks`, the scheduled-task update route), `src/browser_agent/runner.py`
- Test: `tests/platform/test_caller_plans.py`

**Interfaces — Consumes:** `validate_caller_plan`, `PlanValidationError`, `CALLER_PLANNER_METADATA` (Task 2); `navigation_allowed` from `browser_guard.guards`.

- `Orchestrator.create_task`: a `planner` key in the incoming metadata is dropped. When `metadata.plan` is present (any value, including `[]`), validate it; on success store the plan and `metadata.planner = CALLER_PLANNER_METADATA`; on failure raise `PlanValidationError` before any row is written.
- `evaluate_task_policy`: a plan `goto` URL for which `navigation_allowed(url, allowlist)` is false gives `PolicyDecision(False, "plan url not allowlisted", False)` (task `blocked`).
- The four routes return `422` with `detail = {"message": "invalid plan", "errors": [...]}` for `PlanValidationError`. The scheduled-task routes validate `task_template.metadata.plan` when the template has one.
- `TaskRunner.run`: when `metadata.planner.source == "caller"`, the plan is `validate_caller_plan(metadata.plan)` and the heuristic planner is not called; `PlanValidationError` here is a deterministic failure (task `failed`, no fallback plan). Skill resolution still runs on the caller plan.

- [ ] **Step 1: Failing tests**

```python
def test_valid_caller_plan_is_stored_and_marked(client): ...            # 200; metadata.planner.source == "caller"; plan unchanged
def test_invalid_plan_is_rejected_with_422_and_nothing_is_written(client, fake_session):
    r = client.post("/v1/tasks", json=body(plan=[{"action": "goto"}, {"action": "hack"}]), headers=creator)
    assert r.status_code == 422 and [e["step_no"] for e in r.json()["detail"]["errors"]] == [1, 2] and fake_session.added == []
def test_empty_plan_list_is_422(client): ...
def test_plan_goto_outside_allowlist_blocks_the_task(client): ...       # status "blocked", policy.reason "plan url not allowlisted"
def test_caller_cannot_forge_planner_metadata(client): ...              # no plan + metadata.planner {"source": "caller"} -> key absent after creation
def test_matrix_and_schedule_routes_reject_invalid_plans(client): ...   # 422 on both
def test_worker_executes_the_caller_plan_not_the_planner(db, seed_task, site, monkeypatch):
    # HeuristicPlanner.plan patched to fail the test if called; steps in the database equal the caller plan
def test_worker_never_falls_back_for_a_corrupted_caller_plan(db, seed_task, site, monkeypatch): ...   # status failed; no task.plan_fallback_used audit
```

- [ ] **Step 2: Run** `pytest tests/platform/test_caller_plans.py -q`. Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(api): execute validated caller-supplied plans`

### Task 10: Allowlist semantics and readiness

**Files:**
- Modify: `src/browser_agent/policy.py`, `src/browser_agent/api.py` (`readyz`), `.env.example`
- Test: `tests/platform/test_allowlist.py`, `tests/test_policy.py`

**Interfaces — Consumes:** `host_allowed` from `browser_guard.policy`.

- `evaluate_task_policy` checks each `metadata.domains` entry with `host_allowed(domain, sorted(settings.allowlist_domain_set))`: subdomains of a listed domain pass, `*` passes everything, an empty allowlist passes nothing.
- `/readyz`: `checks["allowlist"] = {"ready": bool, "domains_count": int, "allow_all": bool}`. When the allowlist is empty: `ready` false, the warning `ALLOWLIST_DOMAINS is empty: all navigation is blocked`, overall status `degraded`. When the settings object has no `allowlist_domains` attribute (the settings fakes of the existing readiness tests), the check is omitted and the status is not changed.

- [ ] **Step 1: Failing tests**

```python
def test_subdomain_of_a_listed_domain_is_allowed(monkeypatch): ...      # ALLOWLIST "example.com", domains ["app.example.com"] -> allowed
def test_star_allows_any_domain(monkeypatch): ...
def test_empty_allowlist_blocks_every_domain(monkeypatch): ...          # domains ["example.com"] -> "domain not allowlisted"
def test_readyz_reports_an_empty_allowlist(monkeypatch, client):
    body = client.get("/readyz").json()
    assert body["checks"]["allowlist"] == {"ready": False, "domains_count": 0, "allow_all": False}
    assert body["status"] == "degraded" and any("ALLOWLIST_DOMAINS" in w for w in body["warnings"])
def test_readyz_allowlist_ready_with_domains(monkeypatch, client): ...
def test_task_with_empty_allowlist_fails_at_its_first_goto(db, seed_task, site, monkeypatch): ...   # allowed_domains=set() -> status failed
```

- [ ] **Step 2: Run.** Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(policy): deny-all empty allowlist, explicit allow-all, readiness check`

### Task 11: KMS fail closed, session validity, trace access

**Files:**
- Modify: `src/browser_agent/crypto/kms.py`, `src/browser_agent/crypto/__init__.py`, `src/browser_agent/api.py` (`readyz`, `GET /v1/sessions`, `POST /v1/sessions/{name}/validate`, `GET /v1/ops/kms/status`, `GET /v1/artifacts/{id}/content`)
- Test: `tests/platform/test_kms_fail_closed.py`, `tests/test_v13_features.py`, `tests/test_v12_session_vault.py`

**Interfaces — Produces:**

```python
class KmsError(RuntimeError)
LocalKmsProvider(master_key: str | bytes, default_key_id="local-kek-v1")    # KmsError unless the key is exactly 32 bytes
AwsKmsProvider(key_id, region_name="us-east-1", client=None)                # client: a boto3 KMS client, created lazily when None
VaultKmsProvider(vault_addr, token, key_id="browser-agent-session-key", post=None)
    # post(url: str, headers: dict, body: dict) -> dict; default uses urllib.request with a 5 s timeout
provider.status() -> {"provider", "key_id", "status": "active" | "unavailable", "error"?: str, ...}
```

- No provider holds a fallback. Every failure (missing credentials, network error, bad response, empty `VAULT_TOKEN`) raises `KmsError`. The strings `aws-mock-master-key-32bytes-!` and `vault-mock-master-key-32bytes` are deleted.
- Vault Transit: `generate_data_key` posts `{"bits": 256}` to `{vault_addr}/v1/transit/datakey/plaintext/{key_id}` with header `X-Vault-Token`, returns `(b64decode(data.plaintext), data.ciphertext.encode())`. `decrypt_data_key` posts `{"ciphertext": wrapped.decode()}` to `{vault_addr}/v1/transit/decrypt/{key_id}`, returns `b64decode(data.plaintext)`.
- `status()` performs a generate-then-decrypt round trip and reports `unavailable` with the error text instead of raising.
- `decrypt_session_vault_payload` rejects metadata that is not `encrypted` (no plaintext parsing).
- `/readyz`: `checks["kms"] = {"ready": bool, "provider": str, "message": str}`. For `local`, `ready` is whether the key is 32 bytes; a wrong length adds the warning `KMS_MASTER_KEY must be exactly 32 bytes` and makes the status `degraded`. For `aws` and `vault`, `ready` is true with the message `checked by GET /v1/ops/kms/status` (no network call in readiness). When the settings object has no `kms_provider` attribute (existing test fakes), the check is omitted.
- `GET /v1/sessions`: for each listed session not already `revoked`, try to decrypt it; on failure set `status: "invalid"` and `invalid_reason` (the error text). The route never returns an error because of one session. This costs one KMS call per session name.
- `GET /v1/artifacts/{id}/content`: an artifact of type `trace` returns `403` unless the actor has role `operator` or `admin`.

- [ ] **Step 1: Failing tests**

```python
def test_local_key_must_be_exactly_32_bytes():
    for bad in ("short", "x" * 33): 
        with pytest.raises(KmsError): LocalKmsProvider(bad)
def test_aws_failure_raises_and_never_returns_a_key():
    client = Mock(); client.generate_data_key.side_effect = RuntimeError("no credentials")
    with pytest.raises(KmsError): AwsKmsProvider("arn:key", client=client).generate_data_key("arn:key")
def test_aws_round_trip_uses_the_client(): ...
def test_vault_transit_calls_and_round_trip():
    calls = []; provider = VaultKmsProvider("http://vault:8200", "tok", "ba-key", post=fake_transit(calls))
    dek, wrapped = provider.generate_data_key("ba-key")
    assert calls[0][0] == "http://vault:8200/v1/transit/datakey/plaintext/ba-key" and calls[0][1]["X-Vault-Token"] == "tok"
    assert len(dek) == 32 and wrapped.startswith(b"vault:v1:") and provider.decrypt_data_key(wrapped, "ba-key") == dek
def test_vault_without_token_or_with_http_error_raises(): ...
def test_no_mock_key_strings_remain():
    assert "mock-master-key" not in Path("src/browser_agent/crypto/kms.py").read_text(encoding="utf-8")
def test_status_reports_unavailable_instead_of_raising(): ...
def test_plaintext_legacy_session_is_rejected(): ...
def test_readyz_flags_a_wrong_length_local_key(monkeypatch, client): ...       # checks.kms.ready False, status degraded
def test_sessions_list_marks_undecryptable_sessions_invalid(client, monkeypatch): ...   # 200; status "invalid", invalid_reason set; a valid one stays "valid"; a revoked one stays "revoked"
def test_trace_artifact_download_needs_operator_or_admin(client): ...           # creator 403, operator 200
```

- [ ] **Step 2: Run.** Expected: failures.
- [ ] **Step 3: Implement.** Rewrite the AWS and Vault cases in `tests/test_v13_features.py` (lines near 123) to the injected `client` / `post`.
- [ ] **Step 4: Run** `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `fix(security): KMS providers fail closed; real Vault Transit; invalid sessions reported`

---

## Stage 4: documentation and acceptance

### Task 12: Version, documentation parity, manual test guide

**Files:**
- Modify: `pyproject.toml` (`1.5.0`), `src/browser_agent/config.py` (`app_version = "1.5.0"`), `deploy/helm/browser-agent/Chart.yaml` and `values.yaml`, the version sets in `tests/test_v13_features.py:363-364`, `scripts/comprehensive_browser_test.py:89`, `scripts/v14_comprehensive_browser_test.py:190`
- Modify: `README.md` and every file of the AGENTS.md catalog under `DOCS/` except `TEST_REPORT.md` (Task 13)

- [ ] **Step 1: Bump** the version strings; add `"1.5.0"` to the three accepted-version sets. Run `pytest tests/test_v13_features.py -q`. Expected: pass.
- [ ] **Step 2: Write the documentation.** Each file describes the behaviour the code now has. Required content:

| File | Required |
| :--- | :--- |
| `README.md` | v1.5.0; the platform runs on `browser_guard`; a "Breaking changes in v1.5.0" section (below); remove the "Phase 1 only" status note |
| `DOCS/OVERVIEW.md`, `ROADMAP.md`, `IMPLEMENTATION_STATUS.md` | v1.5.0 delivered; Phase 2 moved from candidate to completed; link this plan |
| `DOCS/API.md` | `422` on invalid plan with the `detail` shape; `blocked` reason `plan url not allowlisted`; `503` on the control routes; step `output_data` keys; `guard.*` audit actions; `trace` artifact and its roles; sessions `status: "invalid"` / `invalid_reason`; `/readyz` `checks.allowlist` and `checks.kms`; plans are stored in plaintext and must not carry credentials; session validate is `POST` |
| `DOCS/ARCHITECTURE.md` | worker → `GovernedSession` sequence; `execution/` adapters; Redis keys and channels; remove "the platform does not run on it yet" |
| `DOCS/CONFIGURATION.md` | `WORKER_MAX_POLL_INTERVAL_SECONDS`; `SELF_HEALING_THRESHOLD` default `0.65` and that it is used; `ALLOWLIST_DOMAINS` empty = deny all, `*` = allow all; `KMS_MASTER_KEY` exactly 32 bytes; `REMOTE_TAKEOVER_TIMEOUT_SECONDS` aborts on expiry; `VAULT_ADDR` / `VAULT_TOKEN` now used for real |
| `DOCS/DATA_MODEL.md` | `task_steps.output_data` contract incl. `attempt`; `audit_logs` actions; artifact type `trace`; `metadata.reliability.attempt`, `metadata.planner.source`, `metadata.dlp`; `cluster_nodes` columns as in `models.py` |
| `DOCS/RUNBOOK.md` | v1.5.0 header; re-creating vault sessions after the upgrade; a task stuck in `executing` after a worker crash; Redis down → control routes `503`; reading a failed task (no retry, no DLQ) |
| `DOCS/SECURITY_AND_POLICY.md` | context-level allowlist and DLP; fail-closed KMS; plans carry no credentials; traces are unredacted and restricted; human takeover actions are not evaluated against rules; low-risk tasks go to `pending_approval` |
| `DOCS/OBSERVABILITY.md` | per-step spans with measured durations; `guard.*` audit trail |
| `DOCS/USE_CASES.md` | a caller-supplied multi-step plan; login by human takeover, reuse through the Session Vault |
| `DOCS/DEVELOPMENT.md` | `tests/platform/` catalog; `TEST_REDIS_URL`; the cross-process test |
| `DOCS/manual_test.md` | header v1.5.0; the walkthrough of Task 13 step by step with exact button labels; FAQ (why a step has no screenshot, why a task with a failed step is not in the DLQ, what `503` on Pause means); minimum acceptance checklist; the PowerShell smoke script extended with an invalid-plan `422` check, a caller-plan task and a `/readyz` `checks.allowlist` check |

Breaking changes to state in `README.md`, `DOCS/ROADMAP.md` and `DOCS/RUNBOOK.md`: empty `ALLOWLIST_DOMAINS` now blocks everything; vault sessions created under `KMS_PROVIDER=vault`, under `aws` while AWS was unreachable, under a local key that is not 32 bytes, or stored unencrypted, must be re-created; a failed step now fails the task; steps no longer share one screenshot.

Also correct the six mismatches of spec section 13 (`running` vs `executing`; validate `GET` vs `POST`; threshold 0.6 / 0.65 / 0.75; federation lease TTL and the unimplemented Redis lease; `cluster_nodes` columns; low-risk auto-queue).

- [ ] **Step 3: Parity audit.** For each row of the AGENTS.md section 4 checklist, compare the documents with the code (`grep` each route, payload key, setting name and button label named in the documents) and fix what differs. Run `git diff --check`. Expected: no output.
- [ ] **Step 4: Commit** `docs: v1.5.0 platform on browser_guard`

### Task 13: Acceptance on Docker Compose and the test report

**Files:**
- Modify: `DOCS/TEST_REPORT.md`; `DOCS/manual_test.md` only if the walkthrough shows a label or step is wrong

- [ ] **Step 1: Host gates.** Run `pytest -q`, `python -m compileall src tests worker alembic`, `git diff --check`. Record the exact output lines.
- [ ] **Step 2: Containers.** Ask the owner to start Docker Desktop. Run `docker compose up -d --build`, then `docker compose exec -T api pytest -q` (this run includes the Redis tests through `TEST_REDIS_URL`). Record the output. If Kafka or ZooKeeper sessions are stale: `docker compose restart zookeeper kafka api worker`.
- [ ] **Step 3: `/operations` walkthrough** with the API and the worker in separate containers (spec section 12). Use the browser; record what was observed for each item, including failures:
  1. `/operations` loads with no console or network error.
  2. Create a task with a five-step caller plan on `example.com`; it enters `pending_approval`; **Approve selected** turns from grey to green when the task is selected; approve it.
  3. While it runs: status shows `executing`; live frames arrive; press Pause; click on the canvas; send keys; press Resume; the task completes.
  4. Create and approve a second task with a long `wait`; abort it; status `aborted`.
  5. Visual Step Replay of the first task: per-step durations differ; the screenshot appears on the screenshot step only; the video plays.
  6. A task whose plan clicks a selector that does not exist ends `failed`; `GET /v1/dlq/tasks` does not list it; the worker log shows one attempt.
  7. `POST /v1/tasks` with an invalid plan returns `422`.
  8. A task with `save_session_as`, then a task with `use_session`; revoke the session; a third task using it ends `failed`.
  9. Regression pass over Scheduled Tasks (**Run Now**, pause / resume), Alerts (test dispatch), Trace Inspector, DLQ, metrics, SkillHub, matrix dispatch (**Dispatch Matrix**) on three engines.
  10. The smoke script from `DOCS/manual_test.md` runs to its success line.
- [ ] **Step 4: Write `DOCS/TEST_REPORT.md`**: header v1.5.0, date, commands and real outputs of steps 1 to 3, test counts and module catalog, the list of retargeted and deleted tests with the reason for each, and known limits (below, plus anything found). Record nothing that was not run.
- [ ] **Step 5: Commit** `docs(test): v1.5.0 verification results`

---

## Known limits to record, not to fix here

- A worker that dies mid-task leaves the task in `executing`; nothing re-queues it.
- A retry after an infrastructure error replays the plan from its first step.
- `WS /v1/tasks/{id}/live-stream` has no authentication today and this plan does not add it. Record it in `DOCS/SECURITY_AND_POLICY.md` as an open item.
- The Vault KMS provider is tested against a stubbed transport only.
- `masked_elements_count` in `GET /v1/ops/dlp/status` is not driven by task execution.

## Not in this plan

New plan actions (`select`, `wait` for a selector), action-level approval in the UI, CDP screencast, re-queueing of tasks stuck in `executing`, authentication of the live-stream WebSocket, and everything in spec section 3.
