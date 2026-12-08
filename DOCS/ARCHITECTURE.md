# Architecture

BrowserAgent is engineered around a decoupled tripartite architecture: the **Control Plane**, the **Data Plane**, and the **Governance & Safety Layer**.

Version **1.5.1** (hardening of v1.5.0, whose platform worker runs every task through the `browser_guard` governed session core: stuck-task recovery, run fencing, live-stream tickets, action-level approval) builds upon the foundational capabilities of the Operations Center, multi-tier JWKS/OIDC authentication, S3-compatible artifact storage, Dead Letter Queue (DLQ) quarantine, end-to-end distributed tracing, and Cron task scheduling, while introducing:
- **Bidirectional Remote Takeover (Human-in-the-Loop)**
- **Cross-Browser Matrix Execution Engine (Chromium, Firefox, WebKit)**
- **Zero-Trust Dynamic DLP (Data Loss Prevention) Pipeline**
- **Multi-Cluster Scheduling Federation & Disaster Recovery**
- **KMS Cryptographic Session Vault (Envelope Encryption)**
- **Deterministic Heuristic Selector Self-Healing Cascade**
- **Full-Motion WebM Video Recording & Live WebSocket Streaming**
- **Production Kubernetes Manifests & Enterprise Helm 3 Charts**

---

## Architectural Flowchart

```mermaid
flowchart TB
    subgraph ClientLayer["Client & Ingress Layer"]
        Client["Client / curl / Automation Scripts"]
        OpsCenter["Operations Center (/operations)"]
        LiveWS["WebSocket Live Stream Viewer"]
        CronTrigger["Cron / Manual Dispatch Trigger"]
    end

    subgraph ControlPlane["FastAPI Control Plane (API & Scheduler)"]
        Auth["Auth & RBAC (Local / JWKS / OIDC Code Flow)"]
        Context["Request Context & W3C Traceparent"]
        Scheduler["Scheduled Task Engine (Cron Parser + Redis Lock)"]
        KMS["KMS Envelope Encryption Engine (Local / AWS / Vault)"]
        SessionVault["Session Vault Service (storage_state)"]
        LiveService["Control channel + Live hub (Redis ba:control / ba:live)"]
        APIEndpoints["FastAPI Control Plane Endpoints"]
        TraceBuf["TraceBuffer (In-Memory Ring)"]
        OtlpExporter["OtlpBatchSpanExporter (Async HTTP)"]
    end

    subgraph MessagingCluster["Message Queue & Coordination Layer"]
        KafkaHigh["Kafka Topic: agent.tasks.high"]
        KafkaQueued["Kafka Topic: agent.tasks.queued"]
        KafkaBatch["Kafka Topic: agent.tasks.batch"]
        KafkaDLQ["Kafka Topic: agent.tasks.dlq"]
        RedisStore[("Redis (RateLimit, WorkerLock, SchedulerLease, ba:control, ba:live)")]
    end

    subgraph DataPlane["Worker Fleet (Execution Pools & Engines)"]
        WorkerConsumer["worker.consumer (Priority Partitioning)"]
        TaskRunner["TaskRunner (SessionConfig per task)"]
        Playwright["browser_guard GovernedSession on Playwright (Chromium/Firefox/WebKit)"]
        DLPService["Context DLP mask + event Redactor"]
        SelfHealing["HeuristicLocatorResolver (SELF_HEALING_THRESHOLD)"]
        VideoRecorder["WebM Full Video Recorder"]
        LiveCapture["FrameSink (frame per action, 1/s while paused)"]
        SessionCrypto["Session Vault (TaskArtifactVaultStore + KMS)"]
    end

    subgraph PersistenceLayer["Persistence & External Telemetry"]
        PostgresDB[("PostgreSQL (Tasks, Schedules, Audit Trails)")]
        ArtifactStore["ArtifactStore (Local FS / MinIO / S3)"]
        ExternalAPM["External APM (Jaeger / Tempo / OTel Collector)"]
        ExternalIdP["Enterprise IdP (Keycloak / Okta / Azure AD)"]
    end

    ClientLayer --> Context
    Context --> Auth
    Auth <--> ExternalIdP
    Auth --> APIEndpoints
    APIEndpoints --> PostgresDB
    APIEndpoints --> RedisStore
    APIEndpoints --> KafkaHigh
    APIEndpoints --> KafkaQueued
    APIEndpoints --> KafkaBatch
    Scheduler --> RedisStore
    Scheduler --> PostgresDB
    Scheduler --> KafkaQueued
    APIEndpoints --> SessionVault
    SessionVault --> KMS
    APIEndpoints --> LiveService
    LiveWS <--> LiveService
    TraceBuf --> OtlpExporter
    OtlpExporter --> ExternalAPM

    KafkaHigh --> WorkerConsumer
    KafkaQueued --> WorkerConsumer
    KafkaBatch --> WorkerConsumer
    WorkerConsumer --> TaskRunner
    TaskRunner --> SessionCrypto
    SessionCrypto --> KMS
    TaskRunner --> Playwright
    Playwright --> DLPService
    Playwright --> SelfHealing
    Playwright --> LiveCapture
    LiveCapture --> LiveService
    Playwright --> VideoRecorder
    VideoRecorder --> ArtifactStore
    SessionCrypto --> ArtifactStore
    TaskRunner --> PostgresDB
    TaskRunner --> TraceBuf
```

Architecture Diagram Asset:
![BrowserAgent Architecture](assets/browseragent-architecture-v1.4en.png)

Available Diagram Assets:
- Architecture Diagram: `DOCS/assets/browseragent-architecture-v1.4en.png`

---

## Runtime Components

| Component | Primary Files | Architectural Responsibilities |
| :--- | :--- | :--- |
| **Governed Session Core** | `src/browser_guard/session.py` | Library entry point: `GovernedSession` owns one browser context and runs every action through the gate (control, budget, policy, approval, execute, record). No infrastructure imports. |
| **Core Context Guards** | `src/browser_guard/guards.py` | Context-wide navigation allowlist (redirect hops checked against a canonical URL, blocked navigations cancelled with `204`), optional subresource allowlist, DLP mask installed by init script before first paint, service workers blocked. |
| **Core Policy & Approval** | `src/browser_guard/policy.py`, `src/browser_guard/approval.py` | `RulePolicy` (allow / deny / require_approval on kind, selector, element text, URL; strictest wins), `host_allowed`, fail-closed `DenyApprovalGate`, `CallbackApprovalGate`. |
| **Core Events & Redaction** | `src/browser_guard/events.py`, `src/browser_guard/redaction.py` | Gapless per-session `seq`, redaction before the sink, in-memory and JSON Lines sinks, `audit_failure` block / warn. |
| **Core Control, Vault & Healing** | `src/browser_guard/control.py`, `vault.py`, `healing.py`, `tracing.py` | In-process control channel (pause / resume / abort / human actions), AES-256-GCM session vault with exact 32-byte local key, heuristic locator resolver (threshold 0.65), optional OpenTelemetry spans. |
| **Auth & RBAC** | `src/browser_agent/auth.py` | Issues local dev tokens, validates RS256 JWKS tokens, manages OIDC PKCE Code Flow and HttpOnly session cookies. |
| **Request Context** | `src/browser_agent/request_context.py` | Binds `X-Correlation-ID`, parses W3C `traceparent`, and manages contextual telemetry attributes. |
| **Distributed Tracing** | `src/browser_agent/tracing/` | Creates and propagates spans across processes, maintaining an in-memory ring TraceBuffer for instant inspection. |
| **OTLP Exporter** | `src/browser_agent/tracing/exporter.py` | Background worker asynchronously batching and pushing spans via OTLP HTTP/JSON to external APMs (Jaeger, Datadog). |
| **Alerting & Webhooks** | `src/browser_agent/alerts/` | Evaluates 7 real-time operational reliability rules; non-blocking asynchronous dispatch to Slack/Discord webhooks. |
| **Scheduler Engine** | `src/browser_agent/services/scheduler.py` | 5-field Cron evaluation, distributed Redis leasing locks (TTL 55s), and anti-reentrancy task dispatching. |
| **Federation Manager** | `src/browser_agent/services/federation.py` | `ClusterFederationManager`: node heartbeat registry and leader lease held in the API process memory (optionally mirrored to `cluster_nodes`), leader replaced when its heartbeat is older than `FEDERATION_LEASE_TTL_SECONDS` (default 30 s), admin re-election. No Redis lease. |
| **Zero-Trust Dynamic DLP** | `src/browser_agent/services/dlp.py` + `browser_guard` | Regex sanitization of Bearer tokens and API keys in metadata and logs (`GET /v1/ops/dlp/status`). The page mask is the core's context init script (`DEFAULT_MASK_SELECTORS`); event redaction is the core `Redactor`. |
| **KMS Cryptographic Engine** | `src/browser_agent/crypto/kms.py` | Envelope encryption using AES-256-GCM; drivers for Local Keystore (exactly 32-byte key), AWS KMS (injectable boto3 client) and HashiCorp Vault Transit (`datakey/plaintext`, `decrypt`) with tenant AAD binding. Fails closed: every failure raises `KmsError`, no fallback keys. |
| **Execution Adapters** | `src/browser_agent/execution/` | Platform implementations of the core ports: `event_sink.py` (`SqlAlchemyEventSink`: live step rows, `guard.*` audits, artifacts, spans), `artifacts.py` (`AsyncArtifactStore`), `vault.py` (`TaskArtifactVaultStore`, `PlatformSessionVault`, `AsyncKms`), `control.py` (`MemoryControlChannel`, `RedisControlChannel`), `live.py` (`MemoryLiveHub`, `RedisLiveHub`), `plan_steps.py` (plan step → `ActionRequest`, `require_approval` / `secret` flags), `steps.py` (`StepTracker`), `session_run.py` (`run_governed`, failure classification, checkpoint after the last step). v1.5.1: `fencing.py` (`new_run_id`, `owns_run`, `LockGuardedControl`, `RunSuperseded`), `tickets.py` (`MemoryTicketStore`, `RedisTicketStore`, `origin_allowed`), `approval.py` (`BrokerApprovalGate`, `MemoryApprovalBroker`, `RedisApprovalBroker`, `build_pending_record`), `policy.py` (`StepApprovalPolicy`). |
| **Stuck-Task Reaper** | `src/browser_agent/services/recovery.py` | (v1.5.1) `recover_stuck_tasks` re-queues `executing` tasks whose task lock is free and republishes stale `queued` tasks; `maybe_sweep` runs it from the worker loop on idle polls under the lock `reaper:sweep`; `POST /v1/ops/tasks/recover-stuck` runs it for one tenant. |
| **Control Plane API** | `src/browser_agent/api.py` | FastAPI application exposing tasks, approvals, sessions, videos, schedules, DLP, matrix, and readiness endpoints. |
| **Operations Console** | `src/browser_agent/templates/operations.html` | Unified web console providing real-time task management, interactive remote takeover, and telemetry dashboards. |
| **Reliability Primitives** | `src/browser_agent/reliability.py` | Token bucket rate limiting, idempotency key guarantees, distributed task locks, and reliability backend abstractions. |
| **Artifact Governance** | `src/browser_agent/storage.py` | Local and S3-compatible artifact storage backend with SHA-256 integrity hashing and tenant path containment. |
| **Worker Consumer Fleet** | `worker/consumer.py`, `worker/runner.py` | Multi-priority Kafka partition consumers (`high`, `queued`, `batch`), dedicated worker pool isolation, retry loops for infrastructure errors (attempt number passed to the runner), task lock heartbeat (`extend_lock`) and `WORKER_MAX_POLL_INTERVAL_SECONDS`. v1.5.1: unique lock owner per process (`<WORKER_SERVICE_ID>:<12 hex>`), claim under the task lock (clears `recovery_pending`, continues attempt numbers), lost-lock flag that aborts the run, reaper sweep on idle polls. |
| **Task Runner Lifecycle** | `src/browser_agent/runner.py` | Builds the plan (caller plan validated, or planner with fallback), resolves skills, writes step rows, builds the `SessionConfig`, runs `run_governed`, then records evaluation, self-healing and takeover audits and the final status (`completed`, `review`, `failed`, `aborted`). |
| **K8s & Helm Blueprints** | `deploy/k8s/`, `deploy/helm/`, `deploy/gitops/` | Production-ready Kubernetes manifests, Enterprise Helm 3 charts, and ArgoCD automated GitOps deployment specs. |

---

## Core Execution & Governance Flows

### 0. Worker → GovernedSession Execution Sequence (v1.5.0)

```mermaid
sequenceDiagram
    participant K as Kafka (agent.tasks.*)
    participant C as worker.consumer
    participant R as TaskRunner
    participant DB as PostgreSQL
    participant GS as GovernedSession (browser_guard)
    participant S as SqlAlchemyEventSink
    participant Redis as Redis (ba:control / ba:live)
    K->>C: task.queued (task_id)
    C->>C: acquire task lock, start lock heartbeat
    C->>R: run_task(task_id, attempt=n)
    R->>R: build plan (caller plan validated, no fallback)
    R->>DB: status executing, step rows (output_data.attempt)
    R->>GS: open(SessionConfig: allowlist, DLP, resolver, vault, control, frame sink)
    loop each plan step
        GS->>Redis: control check (pause / resume / abort / human_action)
        GS->>GS: gate: budget, policy, resolve/heal, approval, execute
        GS->>S: events (action.requested ... action.completed / failed)
        S->>DB: guard.* audit, step row status + duration_ms, artifacts
        GS->>Redis: live frame (ba:live:{task_id})
    end
    GS->>S: artifact.written (html, video, trace), session.ended
    R->>DB: evaluation, final status (fenced by run_id, SELECT ... FOR UPDATE), metadata (dlp, reliability, error)
    R->>Redis: clear ba:control:{task_id}
```

Since v1.5.1 the runner writes a fresh `metadata.reliability.run_id` together with `executing`, and the session runs one more control checkpoint after the last step, so a pause or abort sent during the last step is applied before the run ends.

Failure classes: a `GuardError` that is deterministic (`ActionFailed`, `NavigationBlocked`, `PolicyDenied`, `ApprovalDenied` / `ApprovalTimeout`, `VaultError`, invalid caller plan) ends the task `failed`, one HTML capture, no retry, no DLQ (an approval denied by abort ends it `aborted`). `RunSuperseded` (v1.5.1: the run lost its lock or `run_id`) ends the run without touching the task: no retry, no failure, no DLQ. `SessionAborted` (operator abort or pause timeout) ends it `aborted`. `TargetClosedError`, `AuditUnavailable` and non-guard exceptions are infrastructure errors: the consumer retries up to `MAX_TASK_RETRIES` and then publishes to the DLQ. Each retry replays the plan from step 1; `latest_attempt_steps` keeps the replay view on the newest attempt.

**Redis keys and channels** (when `RELIABILITY_STORE=redis`; otherwise in-process equivalents are used):

| Key / channel | Type | Writer → reader | Lifetime |
| :--- | :--- | :--- | :--- |
| `ba:control:{task_id}` | list (`RPUSH`) | API control routes → worker session | `EXPIRE 3600`; cleared when the task ends |
| `ba:live:{task_id}` | pub/sub channel | worker frames, API takeover/abort events → `WS /v1/tasks/{id}/live-stream` | — |
| `ba:live:latest:{task_id}` | string | worker → `GET /v1/tasks/{id}/live-frame` | `EX 600` |
| `ba:ws-ticket:{ticket}` (v1.5.1) | string | ticket route → WebSocket handshake (`GETDEL`) | `EX LIVE_STREAM_TICKET_TTL_SECONDS` |
| `ba:approval:pending:{task_id}` (v1.5.1) | string | worker approval gate → `GET .../action-approval` | approval timeout + 60 s |
| `ba:approval:decision:{task_id}:{request_id}` (v1.5.1) | list | decision route, abort → worker gate (`BLPOP`) | `EX 600` |
| `ba:approval:decided:{task_id}:{request_id}` (v1.5.1) | string (`SET NX`) | first decision wins | `EX 600` |
| `lock:task:{task_id}`, `lock:reaper:sweep` | string | worker lock / reaper | `TASK_LOCK_TTL_SECONDS` / sweep interval |

### 0a. Stuck-Task Recovery and Run Fencing (v1.5.1)

```mermaid
sequenceDiagram
    participant W1 as Worker A (dies)
    participant L as Redis lock:task:{id}
    participant DB as PostgreSQL
    participant W2 as Worker B (idle poll)
    participant K as Kafka
    W1->>L: acquire, heartbeat every TTL/3
    W1->>DB: executing, reliability.run_id = r1
    Note over W1: process killed: heartbeat stops
    L-->>L: expires after TASK_LOCK_TTL_SECONDS
    W2->>L: acquire lock:reaper:sweep (once per STUCK_TASK_SWEEP_INTERVAL_SECONDS)
    W2->>DB: executing tasks unchanged > STUCK_TASK_GRACE_SECONDS
    W2->>L: acquire lock:task:{id} (proves no live worker)
    W2->>DB: SELECT ... FOR UPDATE; lost steps failed (worker_lost); drop run_id; queued; recovered_count+1, recovery_pending; audit task.recovered
    W2->>L: release lock:task:{id}
    W2->>K: republish task (after commit and release)
    K->>W2: task message
    W2->>L: acquire lock:task:{id}
    W2->>DB: clear recovery_pending, attempt = previous + 1, run_id = r2
    Note over W1,DB: if Worker A was only stalled, its next write sees run_id != r1: dropped, task.stale_run_discarded
```

After `MAX_TASK_RETRIES` recoveries the reaper fails the task into the DLQ (`WorkerLost`) instead. A worker whose heartbeat finds the lock lost sets an in-process flag; `LockGuardedControl` turns it into an `abort` (`lock_lost`) at the next control check.

### 0b. Action-Level Approval (v1.5.1)

```mermaid
sequenceDiagram
    participant GS as GovernedSession (worker)
    participant G as BrokerApprovalGate
    participant R as Redis ba:approval:*
    participant UI as Operations Center (Action Approval panel)
    participant API as FastAPI
    GS->>GS: policy: StepApprovalPolicy (plan_step) or on_heal -> require_approval
    GS->>G: request(action, decision)
    G->>R: SET ba:approval:pending:{task_id} (redacted record, request_id)
    G-->>UI: live event approval_state (pending)
    UI->>API: GET /v1/tasks/{id}/action-approval
    UI->>API: POST /v1/tasks/{id}/action-approval/{request_id} {approved, reason}
    API->>R: Lua: pending request_id matches AND SET NX decided -> RPUSH decision
    API->>API: audit task.action_approved / task.action_denied (409 if not pending)
    G->>R: BLPOP decision (until ACTION_APPROVAL_TIMEOUT_SECONDS)
    G->>R: clear pending; mark decided
    G-->>UI: approval_state (not pending)
    G->>GS: ApprovalOutcome -> execute, or ApprovalDenied / ApprovalTimeout (task failed)
```

`POST /v1/tasks/{id}/abort` during the wait pushes a decision with the reserved `aborted` marker, so the session returns `aborted` at once.

### 0c. Live-Stream Ticket Handshake (v1.5.1)

1. The Operations Center calls `POST /v1/tasks/{id}/live-stream/ticket` (authenticated, tenant-checked) and receives `{ticket, expires_in}`.
2. It opens `WS /v1/tasks/{id}/live-stream?ticket=...`; the API checks `Origin` (`LIVE_STREAM_ALLOWED_ORIGINS` or same host), consumes the ticket (`GETDEL ba:ws-ticket:{ticket}`) and compares its task id.
3. On success it subscribes to `ba:live:{task_id}`; on refusal it accepts, closes with `4401`, and audits `task.live_stream_denied`; the page shows `Live stream not authorised` and does not fall back to polling.

### 1. Bidirectional Remote Takeover (HITL) Control Flow
1. While monitoring live browser streaming in the Operations Center, an operator encounters an interactive roadblock (e.g., CAPTCHA, 2FA challenge).
2. The operator presses **Pause**, triggering `POST /v1/tasks/{id}/pause`.
3. The API pushes a `pause` command to `ba:control:{task_id}` and publishes a `takeover_state` event; if Redis is unreachable the route returns `503 control channel unavailable`.
4. At the start of its next step (control commands are checked at gate entry; a running action, including a `wait`, is not interrupted) the worker's `GovernedSession` pauses (`control.paused`), publishes one live frame per second, and applies queued human actions.
5. The operator clicks directly on the stream canvas or sends keys, calling `POST /v1/tasks/{id}/interact` (`human_action` command).
6. The session performs the action with Playwright primitives and records `human.action` (policy rules are not evaluated for human actions; context guards still apply).
7. Upon clearing the challenge, the operator presses **Resume** (`POST /v1/tasks/{id}/resume`). The session records `control.resumed` with the duration; at completion the runner sets `task.human_intervened = True`. A pause longer than `REMOTE_TAKEOVER_TIMEOUT_SECONDS` aborts the task.

### 2. Zero-Trust Dynamic DLP & Visual Masking Pipeline
1. **DOM Pixel-Level Blur Masking**:
   - The `GovernedSession` installs the mask as a context init script before first paint in every document and frame, targeting `input[type="password"]` and the other `DEFAULT_MASK_SELECTORS` with `filter: blur(8px)` (when `DLP_ENABLED` and `DLP_MASK_PASSWORDS`).
   - Any screenshot artifact, WebM recording frame, or WebSocket broadcast stream captures blurred pixels at the source, preventing cleartext exposure.
2. **Regex Token Scrubbing**:
   - Outgoing strings are continuously scanned against high-entropy patterns matching Bearer tokens, JWT signatures, OpenAI API keys, AWS secret keys, and PEM blocks, replacing them with sanitized placeholders (e.g., `[REDACTED_TOKEN]`).
3. **Recursive Metadata Sanitization**:
   - Before task metadata, step payloads, or audit trails are persisted to PostgreSQL or emitted to OpenTelemetry spans, dictionary keys containing sensitive names (`password`, `token`, `secret`, `authorization`) are scrubbed recursively.

### 3. Session Vault KMS Envelope Encryption Flow
1. When a task with `metadata.save_session_as` completes, the session vault captures `context.storage_state()` (cookies and local storage tokens).
2. The system initiates envelope encryption:
   - Generates a transient cryptographically secure 256-bit Data Encryption Key (DEK).
   - Encrypts the DEK using the configured Key Encryption Key (KEK) via the active KMS Provider (Local, AWS KMS, or HashiCorp Vault).
   - Encrypts the storage state payload using `AES-256-GCM` with the plaintext DEK, binding `tenant_id` as Additional Authenticated Data (AAD) to prevent cross-tenant substitution attacks.
   - Saves the encrypted ciphertext, nonce, authentication tag, and encrypted DEK metadata to the ArtifactStore.
3. When a later task sets `metadata.use_session`, the vault store loads the newest non-revoked artifact of that name for the tenant, decrypts the DEK via KMS, validates the AAD tag, decrypts the storage state, and opens the browser context with it. A missing, revoked or undecryptable session raises `VaultError` and the task ends `failed`.
4. Operators can run integrity audits via `POST /v1/sessions/{name}/validate` or revoke compromised sessions immediately (`DELETE /v1/sessions/{name}`). `GET /v1/sessions` marks sessions that no longer decrypt as `invalid`.
5. KMS providers fail closed: no fallback keys; plaintext session payloads are rejected.

### 4. Cross-Browser Matrix Execution Flow
1. A user submits a cross-browser matrix run via `POST /v1/tasks/matrix`, specifying target engines (`chromium`, `firefox`, `webkit`).
2. The dispatcher generates a shared `matrix_id` and registers distinct task instances in PostgreSQL, each bound to a specific browser engine.
3. Assigned workers initialize the corresponding Playwright engine instance with isolated browser contexts, storage states, and viewport parameters.
4. Upon execution completion, each engine instance records its verdict, duration, DOM self-healing events, screenshots, and video recordings.
5. The Operations Center aggregates results via `GET /v1/tasks/matrix/{matrix_id}`, displaying a side-by-side comparison of rendering discrepancies, self-healing triggers, and execution durations.

### 5. Multi-Cluster Scheduling Federation & Disaster Recovery
1. Each cluster scheduler node initializes with an assigned `node_id` and geographic `region`.
2. Nodes send heartbeats (`FEDERATION_HEARTBEAT_INTERVAL_SECONDS`, default 10) via `POST /v1/ops/federation/heartbeat`.
3. `ClusterFederationManager` keeps node state and the leader flag in the API process memory (mirrored to the `cluster_nodes` table when a database session is passed). There is no Redis lease:
   - The leader is the node flagged `is_leader`.
   - When the leader's last heartbeat is older than `FEDERATION_LEASE_TTL_SECONDS` (default 30), the next election check promotes a healthy standby node.
4. SRE administrators can inspect cluster topology (`GET /v1/ops/federation/nodes`) or force leadership reassignment via `POST /v1/ops/federation/re-election` for planned maintenance or disaster recovery drills.

### 6. Heuristic Selector Self-Healing Cascade
1. Triggered when Playwright encounters a locator timeout or non-existent selector due to dynamic frontend modifications.
2. The core `HeuristicLocatorResolver` (configured by the worker with `SELF_HEALING_THRESHOLD`) initiates a 3-tier fallback cascade:
   - **Tier 1 (Semantic Attributes)**: Analyzes resilient identifiers (`data-testid`, `aria-label`, `name`, `id`).
   - **Tier 2 (Visible Text Similarity)**: Computes string similarity against button and link text.
   - **Tier 3 (DOM Structural Heuristics)**: Infers target elements based on parent container hierarchies and sibling structures.
3. If the computed similarity reaches the threshold (`SELF_HEALING_THRESHOLD`, default `0.65`), the session adopts the recovered selector, re-evaluates the policy, and executes the step (`action.healed`).
4. The step's `output_data` gets `self_healed: true` and `self_healing`; the runner emits a `task.self_healed` audit event on completion.

---

## Governed Session Core (`browser_guard`)

`browser_guard` is the governance layer extracted as a library (Phase 1 of the design in [superpowers/specs/2026-12-08-governed-session-core-design.md](./superpowers/specs/2026-12-08-governed-session-core-design.md)). It imports nothing from `browser_agent`, SQLAlchemy, FastAPI, Redis, Kafka or boto3 (enforced by `tests/core/test_boundary.py`), reads no environment variables and is async only. Since v1.5.0 (Phase 2) the platform worker runs every task on it through the adapters in `src/browser_agent/execution/`.

```
+--------------------------------------------------------------+
|  Entry points (who produces ActionRequests)                   |
|  [now] GovernedSession action API  [later] agent loop         |
|  [later] framework adapters        [later] CDP proxy          |
+-------------------------------+------------------------------+
                                |
+-------------------------------v------------------------------+
|  browser_guard (core, no infrastructure)                      |
|  Action gate: control -> budget -> policy -> approval ->      |
|               execute -> record                               |
|  Context guards: navigation allowlist, DLP init script        |
|  Observation, session vault, control channel, budgets         |
|  Ports: EventSink, ArtifactStore, ApprovalGate, KmsProvider,  |
|         ControlChannel, FrameSink, BrowserProvider, Policy,   |
|         VaultStore, LocatorResolver                           |
+-------------------------------+------------------------------+
                                |
+-------------------------------v------------------------------+
|  browser_agent (platform host): execution/ adapters implement |
|  the ports with SQLAlchemy, ArtifactStore, KMS and Redis      |
+--------------------------------------------------------------+
```

### Gate order

Every `gs.act(request)` (and `goto`, `click`, `fill`, `press`, `select`, `wait_for`, `extract_text`, `screenshot`, plus kinds added with `register_action`) runs under one per-session lock:

1. **Control check**: pending `abort` raises `SessionAborted`; `pause` blocks until `resume`, `abort` or `pause_timeout_seconds` (timeout aborts).
2. **Request**: `action.requested` is recorded with secret arguments replaced by `[SECRET]`. If it cannot be recorded (`audit_failure="block"`), `AuditUnavailable` is raised and nothing else runs.
3. **Budget**: `max_actions` / `max_duration_seconds`; exceeding emits `budget.exceeded`, raises `BudgetExceeded` and the session refuses further actions.
4. **Navigation pre-check** (`goto`): only `http`/`https` on an allowed host, or `about:blank`; otherwise `NavigationBlocked`.
5. **Policy pre-check**: a raising policy counts as deny (`PolicyDenied`).
6. **Target resolution**: wait for the element; with a resolver, a missing target may be healed (`action.healed`). When the policy needs element text, or the target was healed, the policy is evaluated again; that final decision is `action.decided`.
7. **Approval** on `require_approval`: `approval.requested` / `approval.resolved`; denied or timed out raises `ApprovalDenied` / `ApprovalTimeout`.
8. **Execute and record**: `action.completed` with a real per-action `duration_ms`, or `action.failed` and `ActionFailed` with the error text redacted.

`session.started` is the first event and `session.ended` (`status` `ok`, `error`, `aborted` or `budget_exceeded`) the last; trace and video artifacts are written just before it.

### Two levels of governance

- **Context level** (always on, including `raw_page()` use, popups and human actions): navigation allowlist on main frame, sub-frames and popups. Playwright does not route redirect hops again, so the guard fetches each checked navigation itself with redirects off, resolves every `Location` to a canonical absolute URL (ambiguous values are blocked) and hands the browser only that URL; on WebKit, which cannot fulfil a redirect, the guard follows the chain itself. A blocked navigation is answered with `204 No Content` so the browser cancels it and keeps the current page. DLP mask stylesheet via `add_init_script` in every document and frame. Service workers blocked.
- **Action level** (only for actions sent through the gate): policy, approval, budgets, per-action events.

`gs.raw_page()` hands out the real Playwright page; from then on the session records `raw.accessed` once and every later event, including `session.ended`, carries `action_level_governed: false`. Actions taken on the raw page are not policy-checked or recorded as actions; only the context-level guards apply to them.

Human takeover actions (`human_action` while paused) are recorded as `human.action` and bound by the context guards, but `RulePolicy` rules are not evaluated for them. Typed text is recorded as `[SECRET]` plus its length and added to the session's secret set.

Known limits: the route guard does not see Playwright API requests (`page.request`, `context.request`) or WebSockets; on WebKit a redirected document keeps its original URL; guard-fulfilled navigations are fully buffered by Playwright, and Chromium treats a fulfilled document as a public address space, so such pages cannot then reach loopback or private-network addresses (Private Network Access). Playwright traces are never redacted and are always marked `unredacted: true`.
