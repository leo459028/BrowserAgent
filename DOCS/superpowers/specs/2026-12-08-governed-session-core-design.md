# Design: Governed Session Core (`browser_guard`)

*Date: 2026-12-08 · Status: Draft for approval · Applies on top of BrowserAgent v1.4.2*

Items marked **[call]** are decisions made by the author of this document, not by the project owner. They are listed together in section 14 so they can be checked or overturned in one pass.

---

## 1. Intent

BrowserAgent's distinctive value is governance of browser automation: who may do what, what is masked, who can intervene, and what can be proven afterwards. Today that value is only reachable by deploying the whole platform (PostgreSQL, Kafka, Redis, MinIO, its own tenant tables). No other project can import it.

This design extracts the governance into a library, `browser_guard`, that any Python project can import with no infrastructure, and that wraps the caller's own automation (a Playwright script today, an LLM agent loop later). The existing platform then becomes one host built on that library.

The owner chose this direction ("route A") over building an agent loop into the core. Two future extensions were discussed and must stay possible without changing the core: a built-in agent loop, and governance of third-party agent frameworks through framework adapters or a CDP proxy.

## 2. Goals

1. A project can `pip install` the package and run a governed browser session with zero external services.
2. Every action passes one gate that can allow, deny, or wait for a human, and every step is recorded as it happens.
3. Domain allowlisting, DLP masking and recording hold regardless of how the browser is driven inside the session.
4. The platform worker executes tasks through the library, and its human-takeover, abort and live-view features work across the API and worker processes.
5. Nothing in the core has to change to add an agent loop, a framework adapter or a CDP proxy later.

## 3. Non-goals (this design)

- An LLM agent loop, planner, or natural-language task execution.
- Framework adapters (browser-use, Stagehand) and a CDP proxy. Only their seams are defined (section 11).
- Replacing Kafka, the scheduler, federation, or the homegrown tracing in the platform. Those are separate proposals.
- Splitting `api.py` or rewriting the Operations Center.
- An action-level approval UI in the platform. The core supports action-level approval; the platform keeps task-level approval for now.
- A synchronous API. The core is async only.
- Non-Python consumers.

## 4. Anti-goals

- **Governance that can be silently bypassed.** If a guarantee only holds for some ways of driving the browser, the documentation and the event log must say so.
- **Fail-open security.** A missing KMS credential, an unreachable audit sink, or a policy error must stop the action, not proceed with a weaker substitute.
- **Speculative abstractions.** No empty `AgentLoop`, `Planner` or `Proxy` classes. Seams are contracts that the first version already uses.
- **Infrastructure in the core.** The core must not import the platform, SQLAlchemy, FastAPI, Redis, Kafka or boto3.

## 5. Constraints

- Python 3.12, Playwright (Chromium, Firefox, WebKit), pytest. Same repository.
- `AGENTS.md`: avoid new tables and migrations; verify through `/operations`; keep `DOCS/` in parity; record real results in `DOCS/TEST_REPORT.md`.
- Existing REST routes, payload keys and Operations Center button labels stay as they are.
- No database migration is required by this design.

## 6. Approaches considered

| Approach | What it is | Trade-off |
| :--- | :--- | :--- |
| **A. Governance kernel (chosen)** | A library that wraps the caller's automation. Platform becomes a host on top. | Unique value, small core, usable by scripts and agents alike. Requires inverting the platform's internals. |
| B. Agent in the core | The module takes a natural-language task and completes it. | Competes with existing agent frameworks, reverses the documented "no external LLM" stance, and still needs everything in A first. |
| C. Keep as a service, add an SDK | Other projects call the REST API. | No refactor, but every consumer must deploy five services, and the caller's own automation still cannot be governed. |

The owner picked A. B stays possible as an add-on package (section 11). C remains available because the platform keeps its API.

## 7. Architecture

Three layers; this design builds the first two.

```
+--------------------------------------------------------------+
|  Entry points (who produces ActionRequests)                   |
|  [v1] GovernedSession action API   [later] agent loop         |
|  [later] framework adapters        [later] CDP proxy          |
+-------------------------------+------------------------------+
                                |
+-------------------------------v------------------------------+
|  browser_guard (core, no infrastructure)                      |
|  Action gate: policy -> approval -> execute -> record         |
|  Context guards: network allowlist, DLP init script, tracing  |
|  Observation, session vault, control channel, budgets         |
|  Ports: EventSink, ArtifactStore, ApprovalGate, KmsProvider,  |
|         ControlChannel, FrameSink, BrowserProvider, Policy    |
+-------------------------------+------------------------------+
                                |
+-------------------------------v------------------------------+
|  browser_agent (platform host, existing)                      |
|  Adapters: SQLAlchemy event sink, S3 artifact store,          |
|            Redis control channel and frame sink               |
|  Unchanged: auth/RBAC, approval, scheduler, DLQ, alerts, UI   |
+--------------------------------------------------------------+
```

### Packaging **[call]**

- One repository, one distribution, two import packages: `src/browser_guard/` (core) and `src/browser_agent/` (platform).
- Base dependencies are the core's only: `playwright`, `cryptography`. `opentelemetry-api` is an optional extra. Everything the platform needs moves to a `server` extra. `requirements.txt` keeps installing everything.
- A test enforces the boundary: importing `browser_guard` must not import `browser_agent`, `sqlalchemy`, `fastapi`, `redis`, `confluent_kafka` or `boto3`.
- The core reads no environment variables and holds no module-level singletons. All configuration is passed in explicitly.

## 8. Core design

### 8.1 Session and action API

```python
from browser_guard import GovernedSession, SessionConfig, RulePolicy

config = SessionConfig(
    policy=RulePolicy(
        allow_domains=["example.com"],
        require_approval=[{"kind": "click", "text_matches": r"(?i)submit|pay|delete"}],
    ),
)

async with GovernedSession.open(config) as gs:
    await gs.goto("https://example.com/login")
    await gs.fill("#user", "alice")
    await gs.fill("#pass", secret_value, secret=True)   # never logged
    await gs.click("role=button[name='Sign in']")
    obs = await gs.observe()                            # redacted, marked untrusted
    await gs.vault.save("portal_session")
```

- `GovernedSession` owns one browser context. The caller never launches the browser; a `BrowserProvider` does (local launch by engine, or connect to a remote endpoint).
- Built-in action kinds: `goto`, `click`, `fill`, `press`, `select`, `wait_for`, `extract_text`, `screenshot`. The set is open: callers register a custom kind with an executor through `gs.register_action(kind, executor)`, and `gs.act(ActionRequest)` is the single path all kinds use.
- **`GovernedSession` is not a drop-in Playwright `Page`.** Proxying the full Page and Locator surface cannot be made airtight. Instead there is an explicit escape hatch: `gs.raw_page()` returns the real Playwright page, emits a `raw.accessed` event, and from then on the session's events carry `action_level_governed: false`. Context-level guards (8.3) still apply to raw use.
- A failed action raises. The caller decides whether to continue. Nothing is swallowed.

### 8.2 The action gate

Every action, from any entry point, goes through the same pipeline:

1. **Request.** Build an `ActionRequest`: `id`, `kind`, `target`, `args`, `source` (`api`, `human`, later `agent`, `adapter:<name>`, `cdp`), current `url`, timestamp. Arguments flagged secret are replaced by a placeholder before anything is recorded.
2. **Control check.** Apply pending control commands (8.6). Abort raises `SessionAborted`. Pause blocks here until resume, abort or timeout.
3. **Budget check.** Enforce `max_actions` and `max_duration_seconds`; a cost hook is optional. Exceeding raises `BudgetExceeded` and ends the session.
4. **Policy.** `Policy.evaluate(request, session_state)` returns `allow`, `deny` or `require_approval`, with a reason and rule id. A policy that raises is treated as `deny`.
5. **Approval.** On `require_approval`, `ApprovalGate.request(request)` is awaited with no built-in upper bound other than the configured timeout. Outcomes: approved, denied, timed out (treated as denied).
6. **Resolve and execute.** Resolve the target (8.7) and perform the action.
7. **Record.** Emit events for each stage as it happens (8.4), not at the end of the session.

`Policy` is a protocol. The core ships `RulePolicy`, a declarative policy covering: allowed navigation domains, allow / deny / require-approval rules matched on action kind, target selector, element text and URL pattern. Engines such as OPA or Cedar can be plugged in behind the protocol later; none is included.

Errors: `PolicyDenied`, `ApprovalDenied`, `ApprovalTimeout`, `NavigationBlocked`, `SessionAborted`, `BudgetExceeded`, `AuditUnavailable`.

### 8.3 Context-level guards

These are installed on the browser context, so they hold for raw page use and for any future entry point.

- **Network allowlist.** A context-wide route handler aborts any main-frame or sub-frame navigation whose host is not in `allow_domains` (exact host or subdomain). This closes the current gap where only `goto` is checked and a click or redirect leaves the allowlist. Subresource requests (scripts, images, XHR) are governed by `subresources: "any" | "allowlist"`, default `"any"` **[call]**, because strict mode breaks most sites that use CDNs. Service workers are blocked by default so they cannot issue requests outside the route handler. Every blocked request emits `navigation.blocked`.
- **DLP masking.** The masking stylesheet is installed with a context init script, so it is present in every document and frame before first paint. This replaces the current approach of injecting a style tag after the page has loaded and only when matching elements are already present. Mask selectors are configurable; the current list is the default.
- **Empty allowlist.** In the core, an empty `allow_domains` blocks all navigation. Allowing every domain requires the explicit value `["*"]` **[call]**. This differs from the platform today, where an empty `ALLOWLIST_DOMAINS` allows everything; section 9 covers the migration.
- **Recording.** Video recording and Playwright tracing are both optional and off by default in the core **[call]**. Both pass through the `ArtifactStore` port. A Playwright trace contains action arguments, DOM snapshots and network bodies that neither CSS masking nor the redactor can clean, so a trace is always written with `unredacted: true` in its artifact metadata and in its `artifact.written` event. The secret-handling guarantee in this document covers events, observations, screenshots, video and HTML artifacts; it does not cover traces.

Stated limit: CSS masking protects pixels (screenshots, video, live frames). It does not change DOM values. Text leaving the session is covered separately by redaction (8.5).

### 8.4 Events

The event log is the single record used for audit and replay, and later for agent trajectories and evaluation.

`SessionEvent`: `session_id`, `seq` (monotonic per session), `ts`, `type`, `payload`.

Types: `session.started`, `action.requested`, `action.decided`, `approval.requested`, `approval.resolved`, `action.completed`, `action.failed`, `action.healed`, `observation.captured`, `artifact.written`, `navigation.blocked`, `control.paused`, `control.resumed`, `control.aborted`, `human.action`, `raw.accessed`, `budget.exceeded`, `session.ended`.

- `EventSink` is a protocol with one async method. The core ships an in-memory sink and a JSON Lines file sink.
- Events are emitted as they occur, with real per-action durations.
- If `action.requested` cannot be recorded, the action does not run and `AuditUnavailable` is raised. This is configurable as `audit_failure: "block" | "warn"`, default `"block"` **[call]**.
- Payloads pass through redaction before emission.
- When `opentelemetry-api` is installed, each action is also a span. The core ships no exporter and no trace buffer.

### 8.5 Observation and redaction

- `gs.observe()` returns an `Observation`: URL, title, an accessibility snapshot of the page as text, and optionally a screenshot. It is the one sanctioned way to get page content out of a session for a model or a log.
- Observations, extracted text, event payloads and HTML artifacts all pass through the same `Redactor`. The current regex rules are the default rule set; rules are configurable.
- Every observation carries `untrusted: true`. Page content is data, never instructions; a future agent loop must treat it that way.
- The accessibility snapshot relies on a Playwright API newer than the currently pinned minimum (`>=1.46`). The builder must confirm the exact minimum version and raise the pin.

### 8.6 Control channel and live view

- `ControlChannel` is a protocol delivering commands for a session: `pause`, `resume`, `abort`, and `human_action` (click at coordinates, type, press, scroll). The core ships an in-process implementation.
- Commands are applied at the gate's control check and continuously while paused.
- Human actions enter the gate with `source="human"` and are recorded as `human.action`, including a best-effort description of the element under the coordinates. They are subject to the control state, budgets and all context-level guards (a human click cannot navigate outside the allowlist). `RulePolicy` rules are not evaluated for them **[call]**: the operator is the human check that `require_approval` exists to provide, and coordinate input cannot be matched reliably against selector and text rules. This limit is stated in the documentation. A stricter mode can be added behind the same gate later.
- A pause has a timeout (`pause_timeout_seconds`, default 300). On expiry the session aborts **[call]**; the alternative, auto-resume, would let automation continue unattended after an operator stepped in.
- `FrameSink` is a protocol receiving JPEG frames. Version one keeps the current mechanism (a screenshot after each action and periodically while paused). CDP screencast is a later improvement behind the same protocol.

### 8.7 Target resolution and self-healing

- Targets are Playwright selectors, so role-based and text-based selectors work as they are.
- The existing heuristic self-healing engine moves into the core as an optional `LocatorResolver`. When it substitutes a target it emits `action.healed` with the original target, the replacement, strategy and confidence.
- A healed target is re-evaluated by the policy before execution, because the replacement element may match a rule the original did not.
- `on_heal: "allow" | "require_approval" | "deny"`, default `"allow"` **[call]**.
- One threshold, one source: `0.65`, the value the code uses today. The `0.6` in the documentation and the unused `SELF_HEALING_THRESHOLD=0.75` setting are corrected to match **[call]**.

### 8.8 Session vault

- `SessionVault` saves, loads and revokes a browser storage state by name within a `scope` string. The scope is bound as additional authenticated data, which generalises today's tenant binding.
- Envelope encryption (AES-256-GCM) is kept. `KmsProvider` is a protocol.
- The core ships only `LocalKmsProvider`, and it requires a key of exactly 32 bytes. Today's padding and truncation of wrong-length keys is removed.
- **Security fix.** The current AWS provider falls back to a hard-coded mock key when the AWS call fails, and the Vault provider always uses a hard-coded mock key. Both move to the platform layer and must fail closed. The Vault provider either gets a real Transit implementation or is removed and the documentation corrected; the builder should implement it only if it is small, otherwise remove it **[call]**.
- The stored payload format does not change, so sessions encrypted with a valid 32-byte local key or a real AWS key still decrypt after the move. Sessions encrypted under the removed mock keys or a padded key do not; see section 16.

## 9. Platform migration

The platform keeps its routes, tables and UI. Its internals change as follows.

| Area | Today | After |
| :--- | :--- | :--- |
| Execution | `BrowserRunner.execute` runs the whole plan, swallows step errors, returns at the end | Worker opens a `GovernedSession` per task and runs each plan step through `gs.act` |
| Step records | Written after the run; duration is total time divided by step count; one screenshot shared by all steps | `SqlAlchemyEventSink` writes `task_steps` and `audit_logs` rows as events arrive, with real durations |
| Step failure | Next step still runs; task can still be evaluated as `pass` | First failed step stops the run and the task is marked `failed` **[call]** |
| Plan source | Planner output always overwrites `metadata.plan` | A caller-supplied `metadata.plan` that passes validation is executed; the heuristic planner is used only when none is supplied **[call]** |
| Pause / interact / resume / abort | In-process dictionary; does not cross from API to worker | `RedisControlChannel`; API publishes commands, worker session consumes them |
| Live frames | In-process dictionary | `RedisFrameSink`; the WebSocket endpoint subscribes |
| Allowlist | Checked on `goto` only | Context-level route handler from the core |
| DLP | Style tag injected after load | Context init script from the core |
| KMS | Silent fallback to mock keys | Fail closed |
| Artifacts | Existing stores | Same stores, wrapped to the core's async `ArtifactStore` port |

### Failure handling and retries **[call]**

Today a step failure never raises, so the worker's retry loop only ever sees infrastructure errors. Once step failures raise, replaying a whole task would repeat earlier clicks and submissions, so outcomes are split into two classes:

| Outcome | Task status | Retried | DLQ |
| :--- | :--- | :---: | :---: |
| Action failed, `PolicyDenied`, `NavigationBlocked`, `BudgetExceeded` | `failed` | No | No |
| Operator abort, pause timeout | `aborted` | No | No |
| Browser launch or crash, `AuditUnavailable`, store or database errors | `failed` after retries | Yes, up to `MAX_TASK_RETRIES` | Yes |

- Each attempt has an attempt number carried in every event. Step and audit rows from an earlier attempt are kept, not rolled back, so the record shows what actually ran.
- On a deterministic failure the session still closes cleanly and writes its end-of-run artifacts (HTML, video if enabled). The evaluator records verdict `fail` without scoring.

### Caller-supplied plans **[call]**

- `POST /v1/tasks` validates a supplied `metadata.plan` with the existing plan validator and returns `422` if it is invalid. Nothing is silently replaced by a fallback plan.
- Every `goto` URL in the plan is checked against the allowlist at creation, with the same result as an unlisted `metadata.domains` entry today (task `blocked`).
- The approver sees the plan in **Task Detail**, as today.
- Plans are stored in `tasks.metadata` and `task_steps.input_data` in plaintext and must not carry credentials (section 16).

### Other migration notes

- An empty `ALLOWLIST_DOMAINS` changes meaning from allow-all to deny-all. The readiness endpoint reports it as a failed check, and the release notes call it out.
- Tracing is off by default in the platform. When enabled per task, the trace artifact is downloadable only by `operator` and `admin`.
- When `RELIABILITY_STORE=memory`, the in-process control channel and frame sink are used, so the existing single-process tests keep working.
- The worker stays a synchronous Kafka consumer and runs each task's session with `asyncio.run`.
- Step events are stored in the existing `audit_logs` and `task_steps` tables. No new table.
- The platform's action policy in this phase uses allow and deny only. Task-level approval (`pending_approval` and **Approve selected**) is unchanged.
- When tracing is enabled, the trace is stored as a new artifact type, `trace`. The existing Visual Step Replay keeps working from `task_steps`.

## 10. Delivery phases

1. **Core library.** `browser_guard` complete and tested on its own. No platform file changes except packaging.
2. **Platform on core.** Section 9. Ends with the manual walkthrough passing on Docker Compose with API and worker in separate containers.

Each phase is independently shippable. Versioning **[call]**: the platform release containing phase 2 is `v1.5.0`; the core's public API is declared unstable until then.

## 11. Seams for later work

These are contracts the first version already uses, not placeholders.

| Later addition | Contract it relies on | Known limit to state up front |
| :--- | :--- | :--- |
| Agent loop (add-on package) | `gs.observe()` for input, `gs.act()` for output, budgets, the event log as trajectory | None in the core; the add-on decides its model and prompts |
| Framework adapter | Translate the framework's action hooks into `ActionRequest` with `source="adapter:<name>"` | One adapter per framework; depends on how complete that framework's hooks are |
| CDP proxy | `BrowserProvider` hands out the connection endpoint, so it can hand out the proxy's; proxy turns CDP commands into `ActionRequest` with `source="cdp"` | Coordinates must be mapped back to elements for semantic rules; `Runtime.evaluate` can only be allowed or denied wholesale; Chromium only |

## 12. Testing and verification

**Core (phase 1)**
- Real headless browsers against HTML fixtures served by a local HTTP server started by the test session. No external network.
- Cases: allowlist blocks click-through and redirect navigation; DLP mask present before first paint and in iframes; empty allowlist blocks everything and `["*"]` allows everything; secret arguments absent from every event, observation, screenshot and HTML artifact; a trace artifact is marked unredacted; human actions are recorded and cannot leave the allowlist; deny and approval paths, including approval timeout; pause, human action, resume, abort, pause timeout; budgets; healed target re-evaluated by policy; vault round trip, wrong scope fails, wrong key length rejected; audit sink failure blocks the action; raw page access is flagged.
- The import-boundary test from section 7.
- The allowlist, DLP and gate cases run on Chromium, Firefox and WebKit.

**Platform (phase 2)**
- Existing suite stays green: `pytest -q`, `python -m compileall src tests worker alembic`, `git diff --check`.
- New integration tests with the Redis control channel: a pause issued through the API is observed by a session in a different process.
- `/operations` walkthrough on Docker Compose with separate API and worker containers: create a task with a caller-supplied multi-step plan, approve, watch live frames, pause, click on the canvas, send keys, resume, abort a second task, open Visual Step Replay and confirm per-step durations differ, confirm a task whose step fails ends as `failed` without being retried or sent to the DLQ, confirm an invalid plan is rejected with `422`.
- Real results recorded in `DOCS/TEST_REPORT.md`.

## 13. Documentation impact

Phase 1 adds a core section to `README.md` and `DOCS/ARCHITECTURE.md`, and a library usage guide in `DOCS/DEVELOPMENT.md`. Phase 2 updates every document in the `AGENTS.md` catalog that describes execution, HITL, DLP, KMS, allowlisting or step replay, increments `DOCS/manual_test.md`, and corrects the existing mismatches this review found:

- `running` vs `executing` status name.
- Session validate documented as `GET`, implemented as `POST`.
- Self-healing threshold stated as 0.6, 0.65 and 0.75.
- Federation lease TTL stated as 15 s and 30 s; Redis lease described but not implemented.
- `cluster_nodes` columns differ between `DATA_MODEL.md` and the model.
- Security document shows low-risk tasks queued automatically; the code sends them to `pending_approval`.

Federation and auto-queue behaviour are documented as they actually are; changing them is out of scope.

## 14. Decisions made by the author, for the owner to check

1. One distribution with two import packages and a `server` extra; core package named `browser_guard`.
2. The core exposes an explicit action API and a flagged `raw_page()` escape hatch, not a drop-in Playwright `Page`.
3. Subresource requests default to unrestricted; only navigations are allowlisted by default.
4. An unreachable audit sink blocks actions by default.
5. A pause that times out aborts the session.
6. Self-healed targets are allowed by default, after policy re-evaluation; threshold fixed at 0.65.
7. Vault KMS provider is implemented for real only if small, otherwise removed.
8. Platform: a failed step stops the task and marks it `failed`.
9. Platform: a valid caller-supplied `metadata.plan` is executed instead of being overwritten.
10. Platform release with phase 2 is `v1.5.0`.
11. This document is written in English to match the repository's documentation suite.
12. Empty `allow_domains` means deny-all; `["*"]` is the explicit allow-all. The platform's empty `ALLOWLIST_DOMAINS` changes meaning accordingly.
13. Tracing and video are off by default in the core; a trace is always an unredacted artifact, restricted to `operator` and `admin` in the platform.
14. Human takeover actions are recorded and bound by context-level guards, but not evaluated against `RulePolicy` rules.
15. Deterministic failures (action failed, policy denied, navigation blocked, budget exceeded, abort) are terminal: no retry, no DLQ. Only infrastructure errors retry.
16. An invalid caller-supplied plan is rejected with `422` at creation; plan `goto` URLs are allowlist-checked at creation.

## 16. Owner decisions (2026-12-08)

These came out of an independent builder review and were decided by the owner.

1. **Existing vault sessions: breaking change, no legacy path.** Sessions encrypted under the hard-coded mock keys (any `KMS_PROVIDER=vault` deployment, or `aws` when AWS was unreachable) or under a local key that is not exactly 32 bytes cannot be decrypted after section 8.8 is applied, and are re-created by logging in again. The mock keys are deleted from the code. Required with the change: a readiness check that fails on a local key of the wrong length, `GET /v1/sessions` showing undecryptable sessions as invalid rather than erroring, a release-note entry, and a `DOCS/RUNBOOK.md` step for re-creating sessions.
2. **Plans must not carry credentials.** Logins are done by human takeover and reused through the Session Vault. No secret-reference syntax is added to plan steps. `DOCS/SECURITY_AND_POLICY.md`, `DOCS/API.md` and `DOCS/manual_test.md` state the rule, and that plan contents are stored and displayed in plaintext.

## 17. Phase 2 planning decisions (2026-12-08)

The owner approved the Phase 2 scope and its four stages (execution on the core, cross-process control, contract changes, documentation and acceptance). The items below were decided by the plan's author while reading the platform code. All are **[call]**. The plan is `DOCS/superpowers/plans/2026-12-08-platform-on-core.md`.

1. **Event mapping.** Every core event becomes one `audit_logs` row with action `guard.<event type>`, except `artifact.written`, which keeps the existing action `task.artifact_written`. The summary audits the platform writes today (`task.self_healed`, `task.human_intervened`, `task.aborted`, `task.evaluated`, `task.completed`, `task.review_required`, `task.failed`) are kept.
2. **Screenshots per step.** A step links only the screenshot its own action produced. Steps no longer share one screenshot; a step without one shows none.
3. **Attempts.** Each attempt inserts its own `task_steps` rows, marked with `output_data.attempt`. Task Detail and Visual Step Replay show the latest attempt; the replay timeline shows all of them.
4. **Status is committed when execution starts**, so `executing` is visible while a task runs. A worker that dies mid-task leaves the task in `executing`; recovering such tasks is out of scope and documented in the runbook.
5. **Long pauses.** The worker renews its task lock while a task runs, and the Kafka consumer's `max.poll.interval.ms` is configurable (`WORKER_MAX_POLL_INTERVAL_SECONDS`, default 1800). No session-wide duration budget is set, because paused time would count against it.
6. **Plan vocabulary is unchanged** (`goto`, `click`, `fill`, `press`, `wait`, `extract_text`, `screenshot`). A translation layer maps steps to core actions. No new plan actions in this phase.
7. **Plan source.** A plan supplied at creation is marked `metadata.planner.source = "caller"`; a caller-supplied `metadata.planner` is discarded. The worker never replaces a caller plan with a fallback plan.
8. **Vault failures are terminal.** A `use_session` that is missing, revoked or undecryptable fails the task before a browser starts. A failed `save_session_as` fails the task without a retry, because the plan has already run. Session artifacts stored unencrypted before v1.3 are treated as invalid, like the sessions in section 16.1.
9. **Vault KMS provider** is implemented against the Transit engine (`datakey/plaintext` and `decrypt`). It is tested against a stubbed HTTP transport only; no real Vault server is part of the test plan, and the documentation says so.
10. **Readiness.** An empty allowlist and a local KMS key of the wrong length are reported as failed checks with overall status `degraded`, not `not_ready`, so the API keeps serving while an operator fixes the configuration.
11. **DLP counters.** `dlp_masked` means the mask was installed for the session. `masked_elements_count` in `GET /v1/ops/dlp/status` is no longer driven by task execution (it never crossed processes).
12. **Live frames while paused** are published periodically, as section 8.6 states. The core published them only after an operator input; Phase 2 adds the interval to the core.
13. **Control commands** wait in the channel for up to one hour, so an abort sent before the worker starts still applies. The worker clears the channel when a session ends.

## 15. Left to the builder

- Internal module layout of `browser_guard`, class and method names beyond those shown, and the exact `ActionRequest` / `SessionEvent` field types.
- The matching syntax of `RulePolicy` rules, provided it covers the dimensions in 8.2.
- How frames are throttled, and the Redis key and channel naming.
- How the existing sync artifact stores are wrapped for async use.
- The minimum Playwright version (8.5).
- Whether existing version-named test files are reorganised; new tests go under `tests/core/` and `tests/platform/`.
