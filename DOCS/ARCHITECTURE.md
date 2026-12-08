# Architecture

BrowserAgent is engineered around a decoupled tripartite architecture: the **Control Plane**, the **Data Plane**, and the **Governance & Safety Layer**.

Version **1.5.0-alpha.1** (the v1.4.2 platform plus the `browser_guard` core preview) builds upon the foundational capabilities of the Operations Center, multi-tier JWKS/OIDC authentication, S3-compatible artifact storage, Dead Letter Queue (DLQ) quarantine, end-to-end distributed tracing, and Cron task scheduling, while introducing:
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
        LiveService["LiveTelemetryService (Broadcast & Takeover)"]
        APIEndpoints["FastAPI Control Plane Endpoints"]
        TraceBuf["TraceBuffer (In-Memory Ring)"]
        OtlpExporter["OtlpBatchSpanExporter (Async HTTP)"]
    end

    subgraph MessagingCluster["Message Queue & Coordination Layer"]
        KafkaHigh["Kafka Topic: agent.tasks.high"]
        KafkaQueued["Kafka Topic: agent.tasks.queued"]
        KafkaBatch["Kafka Topic: agent.tasks.batch"]
        KafkaDLQ["Kafka Topic: agent.tasks.dlq"]
        RedisStore[("Redis (RateLimit, WorkerLock, SchedulerLease)")]
    end

    subgraph DataPlane["Worker Fleet (Execution Pools & Engines)"]
        WorkerConsumer["worker.consumer (Priority Partitioning)"]
        TaskRunner["TaskRunner Governance Loop"]
        Playwright["Playwright BrowserRunner (Chromium/Firefox/WebKit)"]
        DLPService["Zero-Trust Dynamic DLP (Mask & Redact)"]
        SelfHealing["Deterministic Heuristic Healing Cascade"]
        VideoRecorder["WebM Full Video Recorder"]
        LiveCapture["Live Frame Broadcaster (2 FPS)"]
        SessionCrypto["Session Vault KMS Decryptor"]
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
| **Federation Manager** | `src/browser_agent/services/federation.py` | Node heartbeat registry, distributed leader lease negotiation, split-brain protection, and failover re-election. |
| **Zero-Trust Dynamic DLP** | `src/browser_agent/services/dlp.py` | Injects CSS Gaussian blur masks on password fields; regex sanitization of Bearer tokens and API keys in metadata and logs. |
| **KMS Cryptographic Engine** | `src/browser_agent/crypto/kms.py` | Envelope encryption using AES-256-GCM; drivers for Local Keystore, AWS KMS, and HashiCorp Vault with tenant AAD binding. |
| **Self-Healing Engine** | `src/browser_agent/services/self_healing.py` | Deterministic 3-tier fallback cascade (semantic attributes, visible text, DOM structural hierarchy) with similarity scoring. |
| **Live Telemetry & HITL** | `src/browser_agent/services/live_telemetry.py` | Low-latency JPEG frame broadcasting via WebSockets, online task cancellation, and reverse control channel dispatching. |
| **Control Plane API** | `src/browser_agent/api.py` | FastAPI application exposing tasks, approvals, sessions, videos, schedules, DLP, matrix, and readiness endpoints. |
| **Operations Console** | `src/browser_agent/templates/operations.html` | Unified web console providing real-time task management, interactive remote takeover, and telemetry dashboards. |
| **Reliability Primitives** | `src/browser_agent/reliability.py` | Token bucket rate limiting, idempotency key guarantees, distributed task locks, and reliability backend abstractions. |
| **Artifact Governance** | `src/browser_agent/storage.py` | Local and S3-compatible artifact storage backend with SHA-256 integrity hashing and tenant path containment. |
| **Browser Execution Runner** | `src/browser_agent/services/browser.py` | Multi-engine Playwright driver (Chromium, Firefox, WebKit), DLP style injection, takeover action consumption, and video capture. |
| **Worker Consumer Fleet** | `worker/consumer.py`, `worker/runner.py` | Multi-priority Kafka partition consumers (`high`, `queued`, `batch`), dedicated worker pool isolation, and retry loops. |
| **Task Runner Lifecycle** | `src/browser_agent/runner.py` | Orchestrates KMS credential loading, skill resolution, execution verification, self-healing audits, and verdict evaluations. |
| **K8s & Helm Blueprints** | `deploy/k8s/`, `deploy/helm/`, `deploy/gitops/` | Production-ready Kubernetes manifests, Enterprise Helm 3 charts, and ArgoCD automated GitOps deployment specs. |

---

## Core Execution & Governance Flows

### 1. Bidirectional Remote Takeover (HITL) Control Flow
1. While monitoring live browser streaming in the Operations Center, an operator encounters an interactive roadblock (e.g., CAPTCHA, 2FA challenge).
2. The operator clicks **Pause Task (Takeover)**, triggering `POST /v1/tasks/{id}/pause`.
3. The API Control Plane flags the task as paused and notifies the active worker via the `LiveTelemetryService`.
4. The worker halts its automation loop, enters a poll-wait state (checking every 100ms), and begins draining the reverse action queue.
5. The operator clicks directly on the stream canvas or enters text in the input box, calling `POST /v1/tasks/{id}/interact`.
6. The worker extracts the interaction command and directly invokes Playwright page primitives (`page.mouse.click()` or `page.keyboard.type()`).
7. Upon clearing the challenge, the operator clicks **Resume Task** (`POST /v1/tasks/{id}/resume`). The worker records the intervention duration, sets `task.human_intervened = True`, and seamlessly resumes the autonomous workflow.

### 2. Zero-Trust Dynamic DLP & Visual Masking Pipeline
1. **DOM Pixel-Level Blur Masking**:
   - Before any page rendering or action execution, `ZeroTrustDLPService` injects dynamic CSS rules into the Playwright frame: targeting `input[type="password"]` and configured secret selectors with `filter: blur(8px)`.
   - Any screenshot artifact, WebM recording frame, or WebSocket broadcast stream captures blurred pixels at the source, preventing cleartext exposure.
2. **Regex Token Scrubbing**:
   - Outgoing strings are continuously scanned against high-entropy patterns matching Bearer tokens, JWT signatures, OpenAI API keys, AWS secret keys, and PEM blocks, replacing them with sanitized placeholders (e.g., `[REDACTED_TOKEN]`).
3. **Recursive Metadata Sanitization**:
   - Before task metadata, step payloads, or audit trails are persisted to PostgreSQL or emitted to OpenTelemetry spans, dictionary keys containing sensitive names (`password`, `token`, `secret`, `authorization`) are scrubbed recursively.

### 3. Session Vault KMS Envelope Encryption Flow
1. Upon successful completion of an authentication task, Playwright invokes `context.storage_state()` to capture cookies and local storage tokens.
2. The system initiates envelope encryption:
   - Generates a transient cryptographically secure 256-bit Data Encryption Key (DEK).
   - Encrypts the DEK using the configured Key Encryption Key (KEK) via the active KMS Provider (Local, AWS KMS, or HashiCorp Vault).
   - Encrypts the storage state payload using `AES-256-GCM` with the plaintext DEK, binding `tenant_id` as Additional Authenticated Data (AAD) to prevent cross-tenant substitution attacks.
   - Saves the encrypted ciphertext, nonce, authentication tag, and encrypted DEK metadata to the ArtifactStore.
3. When subsequent tasks request session reuse, the TaskRunner retrieves the artifact, decrypts the DEK via KMS, validates the AAD tag, decrypts the storage state, and injects it into a fresh Playwright context.
4. Operators can run integrity audits via `GET /v1/sessions/{name}/validate` or revoke compromised sessions immediately (`DELETE /v1/sessions/{name}`).

### 4. Cross-Browser Matrix Execution Flow
1. A user submits a cross-browser matrix run via `POST /v1/tasks/matrix`, specifying target engines (`chromium`, `firefox`, `webkit`).
2. The dispatcher generates a shared `matrix_id` and registers distinct task instances in PostgreSQL, each bound to a specific browser engine.
3. Assigned workers initialize the corresponding Playwright engine instance with isolated browser contexts, storage states, and viewport parameters.
4. Upon execution completion, each engine instance records its verdict, duration, DOM self-healing events, screenshots, and video recordings.
5. The Operations Center aggregates results via `GET /v1/tasks/matrix/{matrix_id}`, displaying a side-by-side comparison of rendering discrepancies, self-healing triggers, and execution durations.

### 5. Multi-Cluster Scheduling Federation & Disaster Recovery
1. Each cluster scheduler node initializes with an assigned `node_id` and geographic `region`.
2. Nodes emit periodic heartbeats (every 5 seconds) to the shared federation registry via `POST /v1/ops/federation/heartbeat`.
3. Leadership is determined via a distributed Redis lease lock with a 15-second TTL:
   - Only the designated Leader node executes Cron evaluations and dispatches tasks.
   - If the Leader node fails to renew its heartbeat within the lease window, healthy standby nodes initiate automatic leader re-election and assume scheduling responsibilities.
4. SRE administrators can inspect cluster topology (`GET /v1/ops/federation/nodes`) or force leadership reassignment via `POST /v1/ops/federation/re-election` for planned maintenance or disaster recovery drills.

### 6. Heuristic Selector Self-Healing Cascade
1. Triggered when Playwright encounters a locator timeout or non-existent selector due to dynamic frontend modifications.
2. The `HeuristicSelfHealingEngine` initiates a 3-tier fallback cascade:
   - **Tier 1 (Semantic Attributes)**: Analyzes resilient identifiers (`data-testid`, `aria-label`, `name`, `id`).
   - **Tier 2 (Visible Text Similarity)**: Computes string similarity against button and link text.
   - **Tier 3 (DOM Structural Heuristics)**: Infers target elements based on parent container hierarchies and sibling structures.
3. If the computed similarity reaches the safety threshold (`0.65`), the engine adopts the recovered selector and re-executes the step.
4. Emits a `task.self_healed` audit event, records the recovery details in step metadata, and highlights the step with a green badge in the Operations Center.

---

## Governed Session Core (`browser_guard`)

`browser_guard` is the governance layer extracted as a library (Phase 1 of the design in [superpowers/specs/2026-12-08-governed-session-core-design.md](./superpowers/specs/2026-12-08-governed-session-core-design.md)). It imports nothing from `browser_agent`, SQLAlchemy, FastAPI, Redis, Kafka or boto3 (enforced by `tests/core/test_boundary.py`), reads no environment variables and is async only. **The platform below does not run on it yet**; that is Phase 2.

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
|  browser_agent (platform host, existing, unchanged so far)    |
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
