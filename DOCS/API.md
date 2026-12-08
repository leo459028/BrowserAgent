# API Specification

Base URL:

```text
http://localhost:8000
```

BrowserAgent enforces multi-tier Authentication and Role-Based Access Control (RBAC). Except for public endpoints (`/healthz`, `/readyz`, `/operations`, `/v1/auth/oidc/*`, and the local token endpoint), all requests require:

```text
Authorization: Bearer <JWT>
```
or an active HttpOnly `ba_session` cookie issued via OIDC SSO.

---

## Authentication & Identity

### `POST /v1/auth/local-token`

Issues signed HS256 local developer tokens for development and testing. Enabled only when `AUTH_LOCAL_TOKENS_ENABLED=true`.

**Request**:
```json
{
  "role": "operator"
}
```

*Available roles*: `creator`, `approver`, `operator`, `admin`.

### `GET /v1/auth/me`

Returns the current authenticated actor context and assigned roles.
- `AUTH_MODE=local`: Verifies local dev tokens using `APP_SECRET_KEY` (HS256).
- `AUTH_MODE=jwks`: Verifies RS256 JWTs using public keys fetched from `AUTH_JWKS_URL` or derived from `AUTH_OIDC_ISSUER_URL`.
- Supports credentials supplied via either `Authorization: Bearer <token>` or the HttpOnly `ba_session` cookie.

### `GET /v1/auth/oidc/login`

Public endpoint. Initiates the Enterprise OIDC Authorization Code Flow with PKCE:
- Generates a cryptographically random PKCE `code_verifier` and SHA-256 `code_challenge`.
- Generates a CSRF-preventing `state` parameter and stores transient verification keys in the cache.
- Returns HTTP 307 redirecting the user to the IdP authorization endpoint (`AUTH_OIDC_AUTHORIZATION_ENDPOINT` or discovered issuer URL).

### `GET /v1/auth/oidc/callback`

Public callback endpoint. Receives authorization `code` and `state` parameters from the identity provider:
- Validates the `state` against session cache to prevent CSRF.
- Exchanges the authorization code and stored `code_verifier` for tokens at the IdP Token endpoint.
- Validates token signatures and claims, issues a secure HttpOnly `ba_session` cookie, and redirects the browser back to `/operations`.

---

## Operations & Platform Health

### `GET /operations`

Renders the **Browser Agent Operations Center** web console. Provides operational access to task management, approvals, production readiness diagnostics, alert rule evaluations, distributed trace inspection, visual step replay, live WebSockets streaming, Session Vault credentials, and cluster federation topology.

*Automatic path redirects*:
- `GET /` ➜ 307 Redirect to `/operations`
- `GET /operation` ➜ 307 Redirect to `/operations`

### `GET /v1/ops/readiness`

Requires `operator` or `admin` role. Returns comprehensive diagnostic checks covering database connectivity, message bus health, artifact backend availability, worker identity, DLQ configurations, production readiness checks, and OpenTelemetry instrumentation state.

**Key Response Fields**:
- `production.status`: `ready`, `degraded`, or `not_ready`.
- `production.checks`: Evaluates disabled local tokens, secret key strength, JWKS/OIDC configurations, Redis reliability, Kafka, and S3 artifact backends.
- `observability.otel_ready`: Indicates log and request schemas have reserved OpenTelemetry fields.
- `observability.log_schema_fields`: Standardized correlation fields included in logs.
- `kubernetes`: `{"in_cluster": bool, "manifests_available": bool}`.
- `otlp`: `{"enabled": bool, "endpoint": str, "queue_size": int, "dropped_spans": int, "exported_spans": int}`.
- `checks.allowlist` and `checks.kms` (v1.5.0): the same configuration checks as `/readyz` (below); their warnings are appended to `warnings`.

### `GET /v1/ops/kms/status`

Requires `operator` or `admin` role. Performs a real data-key round trip (generate, then decrypt) against the configured provider and reports the result. It never returns a 500: any failure, including a local key that is not exactly 32 bytes, is reported as `unavailable`.
- `provider`: Active driver (`local`, `aws`, `vault`).
- `key_id`: Key identifier (e.g., `local-kek-v1`, an AWS key ARN, or the Vault Transit key name).
- `status`: `active` (round trip succeeded) or `unavailable`.
- `error`: Present when `status` is `unavailable`; the provider error text.
- Provider details: `algorithm` and `key_length_bits` (local), `region` (aws), `vault_addr` (vault).

### `GET /v1/ops/queues`

Requires `operator` or `admin` role. Monitors multi-priority queue backlogs and worker pool isolation:
- `queues`: Real-time queue depths across priority topics (`agent.tasks.high`, `agent.tasks.queued`, `agent.tasks.batch`).
- `worker_pool`: Active worker pool name and subscribed topics.
- `metrics`: Counts for `high_priority_routed`, `normal_priority_routed`, and `batch_priority_routed`.

### `GET /v1/ops/alerts`

Requires `operator` or `admin` role. Real-time evaluation of 7 operational reliability rules:
- `evaluation_time`: ISO 8601 evaluation timestamp.
- `summary`: `{"critical": int, "warning": int, "info": int, "healthy": bool}`.
- `metrics_snapshot`: Failure rates, DLQ backlog size, pending approval count, worker heartbeats, and database query latencies.
- `alerts`: List of triggered alert items (containing `rule_id`, `severity`, `message`, `metric_name`, `metric_value`, `threshold`, `recommendation`).
- `webhook_enabled`: Whether Slack/Discord external webhook forwarding is configured.

### `POST /v1/ops/alerts/test-dispatch`

Requires `operator` or `admin` role. Dispatches an immediate test notification to configured Slack/Discord webhooks and records an audit log entry.

**Request Body**:
```json
{
  "rule_id": "test_alert",
  "severity": "info",
  "message": "Manual test notification from operations center"
}
```

### `GET /v1/ops/traces/{trace_id}`

Requires `operator` or `admin` role. Retrieves the end-to-end distributed trace spanning API control plane calls and worker execution steps:
- `trace_id`: 32-character hexadecimal trace identifier.
- `span_count`: Total associated spans.
- `root_service`: Ingress service name.
- `spans`: Hierarchical list of spans (including `span_id`, `parent_span_id`, `name`, `service_name`, timestamps, duration, status, attributes, and events).

### `GET /v1/ops/otlp/status`

Requires `operator` or `admin` role. Reports current telemetry streaming status for the OpenTelemetry OTLP Batch Span Exporter.

### `POST /v1/ops/otlp/flush`

Requires `admin` role. Immediately drains and flushes pending memory trace spans to the external OTLP receiver.

---

## Health & System Telemetry

- `GET /healthz`: Public liveness probe.
- `GET /readyz`: Public readiness probe. Executes `SELECT 1` against the database, then returns `{"status": "ready" | "degraded", "checks": {...}, "warnings": [...]}`. `status` is `degraded` when any configuration check adds a warning; the API keeps serving.
  - `checks.allowlist`: `{"ready": bool, "domains_count": int, "allow_all": bool}`. `ready` is false when `ALLOWLIST_DOMAINS` is empty (warning `ALLOWLIST_DOMAINS is empty: all navigation is blocked`); `allow_all` is true when it contains `*`.
  - `checks.kms`: `{"ready": bool, "provider": str, "message": str}`. For `local`, `ready` is whether `KMS_MASTER_KEY` is exactly 32 bytes (otherwise warning `KMS_MASTER_KEY must be exactly 32 bytes`). For `aws` and `vault`, `ready` is true with message `checked by GET /v1/ops/kms/status` (readiness makes no KMS network call).
- `GET /metrics`: Requires `operator` or `admin` role. Returns Prometheus-compatible operational counters and latencies.

All HTTP responses propagate the `X-Correlation-ID` header. The platform also parses W3C `traceparent` headers to correlate cross-process trace contexts.

---

## Task Lifecycle & Governance

### `POST /v1/tasks`

Requires `creator` or `admin` role. Submits an automation task with optional `Idempotency-Key` header. Duplicate submissions with identical keys and payloads return the existing task; conflicting payloads return HTTP 409.

**Request**:
```json
{
  "title": "Audit Compliance Dashboard",
  "instructions": "Navigate to the partner portal and capture proof of active license.",
  "priority": 1,
  "risk_level": "medium",
  "browser_engine": "chromium",
  "metadata": {
    "start_url": "https://example.com/portal",
    "domains": ["example.com"]
  }
}
```

Every task the policy accepts enters `pending_approval` (whatever its risk level) and needs `POST /v1/tasks/{id}/approve`. A task the policy rejects is stored as `blocked` with `metadata.policy.reason`, for example `domain not allowlisted` (a `metadata.domains` entry outside `ALLOWLIST_DOMAINS`) or `plan url not allowlisted` (a plan `goto` URL outside it). `high`/`critical` risk and instructions containing sensitive keywords are recorded in `metadata.policy` as requiring manual approval.

**Caller-supplied plan (v1.5.0)**: `metadata.plan` is a non-empty list of steps executed in order by the worker, with no planner fallback (`metadata.planner.source = "caller"`). Any `planner` key in the submitted metadata is dropped.

| `action` | Required fields |
| :--- | :--- |
| `goto` | `url` |
| `click` | `target` (CSS selector) |
| `fill` | `target`, `value` |
| `press` | `target`, `value` (key) |
| `wait` | `ms` (non-negative integer) |
| `extract_text` | `target` |
| `screenshot` | (none) |
| `select` (v1.5.1) | `target` (a `<select>` element), `value` (option value) |
| `wait_for` (v1.5.1) | `target` (waits until the element is visible); optional `timeout_ms` |

**Optional step keys (v1.5.1)**:

| Key | Type | Allowed on | Effect |
| :--- | :--- | :--- | :--- |
| `require_approval` | boolean | any action | The step needs an operator's approval before it runs (policy rule `plan_step`); see **Action-level approval** below. A policy deny still wins. |
| `secret` | boolean | `fill`, `select` only | The step's `value` is replaced by `[SECRET]` in every session event, `guard.*` audit row and the approval panel (which shows only its length). |
| `timeout_ms` | positive integer, at most `TASK_TIMEOUT_SECONDS` × 1000 | `wait_for` only | Upper bound for the wait. A larger value is refused with `422` at submission (`POST /v1/tasks`, the matrix route, scheduled-task templates); the core also caps the wait at the action timeout. |

Validation messages for these keys: `select requires target`, `select requires value`, `wait_for requires target`, `timeout_ms is only allowed on wait_for`, `timeout_ms must be a positive integer`, `timeout_ms must be at most <TASK_TIMEOUT_SECONDS × 1000>` (for example `timeout_ms must be at most 120000`), `require_approval must be a boolean`, `secret must be a boolean`, `secret is only allowed on fill and select`.

```json
{
  "title": "Five-step plan",
  "instructions": "Open example.com and capture it.",
  "risk_level": "low",
  "metadata": {
    "domains": ["example.com"],
    "plan": [
      {"action": "goto", "url": "https://example.com"},
      {"action": "wait", "ms": 500},
      {"action": "extract_text", "target": "h1"},
      {"action": "screenshot"},
      {"action": "wait", "ms": 200}
    ]
  }
}
```

An invalid plan is rejected before any task is stored, with HTTP `422`:

```json
{
  "detail": {
    "message": "invalid plan",
    "errors": [
      {"step_no": 1, "action": "goto", "message": "goto requires url"}
    ]
  }
}
```

`step_no` is `0` with `action: null` when `plan` is not a non-empty list. The same `422` applies to `POST /v1/tasks/matrix` and to a scheduled task's `task_template.metadata.plan` on `POST /v1/scheduled-tasks` and `PATCH /v1/scheduled-tasks/{schedule_id}`.

> **Plans are stored in plaintext** (in `tasks.metadata.plan` and step `input_data`). `"secret": true` keeps a value out of the session events, the `guard.*` audit rows and the approval panel, but not out of the stored plan. Never put passwords, tokens or other credentials in a plan; log in by human takeover and reuse the session through the Session Vault (`save_session_as` / `use_session`).

**Execution metadata keys** read by the worker: `start_url`, `plan`, `browser_engine`, `record_video` (default true), `record_trace` (default false), `save_session_as`, `use_session`.

### `GET /v1/tasks`

Requires authenticated actor. Lists recent tasks within the actor's tenant.

### `GET /v1/tasks/{task_id}`

Requires authenticated actor. Retrieves detailed task status and execution results for a tenant-scoped task.

### `POST /v1/tasks/{task_id}/approve`

Requires `approver` or `admin` role. Transitions a task from `pending_approval` to `queued`, routing it to the appropriate priority Kafka topic. The `queued` status is committed before the Kafka message is published, so the worker always reads `queued`. If publishing fails, the task returns to `pending_approval`, a `task.queue_publish_failed` audit entry is written, and the route returns `503 task queue unavailable: ...` (approve again once Kafka is back).

**Task statuses**: `pending_approval`, `blocked`, `queued`, `executing`, `completed`, `review` (evaluation did not pass), `failed`, `aborted`. A deterministic failure (selector not found, navigation blocked, policy denial, invalid caller plan, vault error) ends the task `failed` with `metadata.error = {"type", "message", "step_no"}`, no retry and no DLQ entry. Infrastructure errors (browser crash, audit store unavailable, unexpected exceptions) are retried up to `MAX_TASK_RETRIES` attempts and then sent to the DLQ.

### `GET /v1/tasks/{task_id}/audit`

Requires `approver`, `operator`, or `admin` role. Returns an immutable timeline of audit events associated with the task.

Since v1.5.0 every `browser_guard` session event is audited as `guard.<event type>` with the redacted event payload plus `seq`, `session_id`, `attempt`, `correlation_id` and, when bound to a step, `step_no`. Common actions: `guard.session.started`, `guard.action.requested`, `guard.action.decided`, `guard.action.completed`, `guard.action.failed`, `guard.action.healed`, `guard.navigation.blocked`, `guard.control.paused`, `guard.control.resumed`, `guard.control.aborted`, `guard.human.action`, `guard.approval.requested`, `guard.approval.resolved`, `guard.budget.exceeded`, `guard.raw.accessed`, `guard.session.ended`. Artifact writes are audited as `task.artifact_written`. Platform actions remain: `task.created`, `task.pending_approval`, `task.blocked`, `task.approved`, `task.queued`, `task.plan_fallback_used`, `task.skill_resolution`, `task.execution_started`, `task.evaluated`, `task.completed`, `task.review_required`, `task.failed`, `task.aborted`, `task.self_healed`, `task.human_intervened`, `task.abort_requested`, `task.paused_for_hitl`, `task.resumed_from_hitl`, `task.dlq`, `task.dlq_replayed`, `task.dlq_quarantined`, `task.queue_publish_failed`. Since v1.5.1: `task.recovered` (stuck-task reaper), `task.stale_run_discarded` (a run that lost the task), `task.live_stream_denied` (refused live-stream socket), `task.action_approved` / `task.action_denied` (action-level approval decision).

### `GET /v1/tasks/{task_id}/replay`

Requires `approver`, `operator`, or `admin` role. Returns visual step replay and video metadata:
- `task_id`: Task identifier.
- `trace_id`: Associated distributed trace ID.
- `video_artifact_id`: Artifact identifier for the full-session WebM video recording.
- `video_url`: Direct video streaming URL (`/v1/tasks/{task_id}/video`).
- `steps_visual`: Steps of the latest attempt: `step_no`, `action_type`, `target`, `status`, `duration_ms` (measured), `span_id`, `screenshot_artifact_id` / `screenshot_url` (only for a step whose own action produced a screenshot, otherwise `null`), `dom_summary`, `approval` (v1.5.1: the step's `output_data.approval`, or `null`), `error_message`.
- `evaluation_summary`: Verdict evaluation summary.
- `timeline`: Normalized event timeline combining audit entries, steps (each with `attempt`, `input_data`, `output_data`), artifacts and evaluations.

**Step `output_data` keys** (v1.5.0): `attempt`, `span_id`, `duration_ms`, `value` (e.g., extracted text), `screenshot_artifact_id` (screenshot step only), `dom_summary` (`URL: ...`), `browser_engine`, `self_healed` / `self_healing` (when the selector was healed), `error` / `error_type` (failed step), `approval` (v1.5.1, a step that went through action-level approval: `{"status": "pending"}`, then `{"status": "approved" | "denied" | "timed_out", "approver", "reason"}`).

### `GET /v1/tasks/{task_id}/video`

Requires authenticated actor. Streams the recorded full-motion browser execution video (`video/webm`).

### `POST /v1/tasks/{task_id}/live-stream/ticket` (v1.5.1)

Requires `creator`, `approver`, `operator` or `admin` role. Issues a single-use ticket that authenticates one live-stream WebSocket (a browser cannot send an `Authorization` header on a WebSocket). Response:

```json
{"ticket": "<43 URL-safe characters>", "expires_in": 30}
```

- `expires_in` is `LIVE_STREAM_TICKET_TTL_SECONDS` (default 30). The ticket is bound to the task, the tenant and the caller's email and can be consumed once.
- Stored as `ba:ws-ticket:{ticket}` in Redis (`RELIABILITY_STORE=redis`, consumed with `GETDEL`, so any API replica accepts it) or in the API process (`memory`).
- `404 task not found` for a task outside the caller's tenant (or a malformed id); `503 control channel unavailable` when Redis is unreachable.
- The ticket is a credential: it is never logged or audited, and uvicorn's access and error log lines show `ticket=[REDACTED]`.

### `WS /v1/tasks/{task_id}/live-stream?ticket=<ticket>`

**Breaking change in v1.5.1**: the socket requires a ticket from the route above. The server checks, in order:
1. **Origin**: a browser `Origin` header must match `LIVE_STREAM_ALLOWED_ORIGINS` (comma list of `scheme://host[:port]`, case-insensitive, no trailing slash) or, when that setting is empty, the request's own `Host`. A missing `Origin` (a non-browser client) passes this check; the ticket is still required. A ticket presented from a refused origin is consumed (burned).
2. **Ticket**: present, not expired, not used before, and issued for this task.

A refused connection is accepted and then closed with code **`4401`**, with no data sent; each refusal is audited as `task.live_stream_denied` with `payload.reason` `origin`, `ticket_missing`, `ticket_invalid` or `ticket_task_mismatch` (and `origin` for an origin refusal). When the ticket store (Redis) is unreachable the socket is closed with `1011`. The ticket is required also when `AUTH_ENABLED=false`.

Once accepted, the socket carries real-time browser frames from the worker through the live hub (`ba:live:{task_id}` when `RELIABILITY_STORE=redis`):
- Frames: `{"type": "frame", "task_id", "timestamp", "step_no", "action", "url", "data": "data:image/jpeg;base64,...", "paused": bool}`. One frame after every action, and one per second while the task is paused (`action: "human_takeover"`).
- Takeover state events from the API: `{"type": "takeover_state", "paused": bool, "operator", "reason"?}`.
- Abort event: `{"type": "aborted", "reason"}`; the server closes the socket after it.
- Approval state (v1.5.1): `{"type": "approval_state", "pending": bool, "request_id", "task_id", "timestamp"}` when an action starts or stops waiting for approval; the Operations Center then reloads `GET /v1/tasks/{id}/action-approval`.
- If the live hub (Redis) is unreachable the socket is closed with code `1011`.
- The server watches for the client's disconnect and unsubscribes at once, also when no frame is flowing (after the task ended).

### `GET /v1/tasks/{task_id}/live-frame`

Requires `creator`, `approver`, `operator` or `admin` role. Returns the latest frame (`{"task_id", "frame_available": true, ...frame}`) or `{"frame_available": false, "message": "No active live frame"}`. Since v1.5.1 the task must belong to the caller's tenant (`404 task not found` otherwise, also for an unknown or malformed id). `503 control channel unavailable` when Redis is unreachable.

### `POST /v1/tasks/{task_id}/abort`

Requires `operator` or `admin` role. Online cancellation of an executing task. The command is sent through the control channel (`ba:control:{task_id}`); the worker's session applies it at the start of its next step (an action already running, including a `wait`, is not interrupted), records `task.aborted` and sets the status to `aborted`. Response: `{"aborted": true, "task_id", "message"}`.

Since v1.5.1, if the task's session is waiting for an action approval, abort also resolves that approval as denied with the reserved marker `aborted` (the decision route never sets it), so the task ends `aborted` at once instead of waiting for a decision or the approval timeout.

### Action-level approval (v1.5.1)

A plan step with `"require_approval": true`, or a healed target when `SELF_HEALING_ON_HEAL=require_approval`, makes the worker's session stop before that action and wait up to `ACTION_APPROVAL_TIMEOUT_SECONDS` (default 300) for a decision. The session keeps its task lock while it waits; a pause sent meanwhile applies after the decision, an abort ends the wait at once (see above).

#### `GET /v1/tasks/{task_id}/action-approval`

Requires `approver`, `operator` or `admin` role. Returns `{"pending": false}`, or the redacted pending record with `pending: true`:

```json
{
  "pending": true,
  "request_id": "5f0c...",
  "step_no": 3,
  "kind": "click",
  "target": "#pay-now",
  "original_target": null,
  "strategy": null,
  "confidence": null,
  "value": null,
  "value_length": null,
  "url": "https://shop.example.com/checkout",
  "reason": "plan step requires approval",
  "rule_id": "plan_step",
  "requested_at": 1796000000.0,
  "expires_at": 1796000300.0
}
```

- `value` is the action's value (`fill` / `select` value, `press` key) after redaction; for a `secret` step it is `[SECRET]` and `value_length` is the length of the real value.
- `original_target`, `strategy`, `confidence` are set when the target was healed (rule `on_heal`).
- `requested_at` / `expires_at` are Unix timestamps in seconds.
- `404 task not found` outside the caller's tenant; `503 control channel unavailable` when Redis is unreachable.

#### `POST /v1/tasks/{task_id}/action-approval/{request_id}`

Requires `approver` or `admin` role (an `operator` may read but not decide). Request:

```json
{"approved": true, "reason": "Amount checked against invoice INV-1042"}
```

Response: `{"resolved": true, "task_id", "request_id", "approved": bool}`. The decision binds to the `request_id` the approver saw: a different or stale `request_id`, a second decision (first wins), a decision after the wait timed out, or one for a run the stuck-task reaper recovered (the recovery closes and clears that run's pending record) returns `409 no pending approval for this request`. Each accepted decision writes `task.action_approved` or `task.action_denied` (payload `request_id`, `reason`). An approved action runs; a denied one ends the task `failed` with `metadata.error.type` `ApprovalDenied`, a timed-out one with `ApprovalTimeout` (no retry, no DLQ). `404` outside the tenant; `503` when Redis is unreachable.

**Control route errors (abort, pause, interact, resume)**: `404 task not found` for a task outside the actor's tenant; `503 control channel unavailable` when the Redis control channel cannot be reached (`RELIABILITY_STORE=redis`).

---

## Human-in-the-Loop (HITL) Remote Takeover

### `POST /v1/tasks/{task_id}/pause`

Requires `operator` or `admin` role. Suspends the session at the start of its next step (a running action, including a `wait`, finishes first) and enters interactive HITL mode. Response: `{"paused": true, "task_id", "operator"}`. A pause not resumed within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` (default 300) aborts the task.

```json
{
  "reason": "Resolve interactive Cloudflare challenge"
}
```

### `POST /v1/tasks/{task_id}/interact`

Requires `operator` or `admin` role. Queues a human action (`click` at `x`/`y`, `type` `text`, `press` `key`, `scroll` `delta_x`/`delta_y`) for the live browser. The session applies human actions only while it is paused; each one is audited as `guard.human.action` and is **not** evaluated against policy rules. Response: `{"queued": true, "task_id", "action"}`.

**Click Action**:
```json
{
  "action": "click",
  "x": 350.5,
  "y": 210.0
}
```

**Type Action**:
```json
{
  "action": "type",
  "text": "secure_verification_code_456"
}
```

**Key Press Action**:
```json
{
  "action": "press",
  "key": "Enter"
}
```

### `POST /v1/tasks/{task_id}/resume`

Requires `operator` or `admin` role. Resumes the automated execution loop. Response: `{"resumed": true, "task_id", "operator"}`. On completion the task gets `human_intervened = true` and `metadata.remote_takeover` (interventions with operator and duration, count of human actions).

---

## Cross-Browser Matrix Execution

### `POST /v1/tasks/matrix`

Requires `creator` or `admin` role. Dispatches a unified task concurrently across Chromium, Firefox, and WebKit browser engines.

**Request**:
```json
{
  "title": "Checkout Flow Cross-Browser Layout Verification",
  "instructions": "Navigate to checkout, fill input fields, verify price summary",
  "priority": 1,
  "risk_level": "low",
  "engines": ["chromium", "firefox", "webkit"],
  "metadata": {
    "start_url": "https://example.com/checkout"
  }
}
```

**Response**:
```json
{
  "matrix_id": "matrix-9c3f2e1a4b8d",
  "total_tasks": 3,
  "tasks": [
    {
      "task_id": "acb1ceb5-84b6-4ecf-bdcf-9c0c3d547956",
      "browser_engine": "chromium",
      "status": "pending_approval",
      "title": "[Chromium] Checkout Flow Cross-Browser Layout Verification"
    },
    {
      "task_id": "2893b283-9402-4d41-84c4-a8bb4499221d",
      "browser_engine": "firefox",
      "status": "pending_approval",
      "title": "[Firefox] Checkout Flow Cross-Browser Layout Verification"
    },
    {
      "task_id": "3655d0c8-5308-4ec0-a1a7-90dd7607e6be",
      "browser_engine": "webkit",
      "status": "pending_approval",
      "title": "[Webkit] Checkout Flow Cross-Browser Layout Verification"
    }
  ]
}
```

### `GET /v1/tasks/matrix/{matrix_id}`

Requires authenticated actor. Retrieves aggregated cross-engine execution metrics, verdicts, duration differences, and screenshots.

---

## Zero-Trust Dynamic DLP (Data Loss Prevention)

### `GET /v1/ops/dlp/status`

Requires `operator` or `admin` role. Reports the DLP settings, the regex rule names and the number of masked tasks:

**Response**:
```json
{
  "enabled": true,
  "mask_passwords": true,
  "redact_tokens": true,
  "active_rules": [
    "password_kv",
    "bearer_token",
    "jwt_pattern",
    "openai_api_key",
    "aws_access_key",
    "private_key_pem",
    "credit_card"
  ],
  "status": "active",
  "masked_tasks_count": 12
}
```

- `masked_tasks_count` (v1.5.1) is the number of tasks of the caller's tenant with `tasks.dlp_masked = true`, read from the database.
- **Breaking change in v1.5.1**: `masked_elements_count` and `redacted_strings_count` were removed (no task execution ever drove them).

---

## Multi-Cluster Scheduling Federation

### `GET /v1/ops/federation/nodes`

Requires `operator` or `admin` role. Returns cluster topology, node health, heartbeat latencies, the designated leader node and `lease_ttl_seconds` (`FEDERATION_LEASE_TTL_SECONDS`, default 30). Node state is held in the API process memory by `ClusterFederationManager` (no Redis lease).

### `POST /v1/ops/federation/heartbeat`

Invoked periodically by cluster nodes to renew distributed leadership leases:

```json
{
  "node_id": "cluster-node-tokyo-01",
  "region": "ap-northeast-1",
  "active_schedules_count": 8,
  "metadata": {"cpu_usage": 0.25, "memory_usage": 0.42}
}
```

### `POST /v1/ops/federation/re-election`

Requires `admin` role. Forces leadership migration to a specified backup node for maintenance or disaster recovery.

```json
{
  "target_node_id": "cluster-node-osaka-02"
}
```

---

## Scheduled Tasks Engine

- `POST /v1/scheduled-tasks`: Creates an automated Cron schedule.
- `GET /v1/scheduled-tasks`: Lists active schedules for the current tenant.
- `PATCH /v1/scheduled-tasks/{schedule_id}`: Modifies schedule parameters or pauses by setting `is_active: false`. `creator` and `admin` may change any field; `operator` may change only `is_active` (pause / resume; any other field returns `403 insufficient role`).
- `POST /v1/scheduled-tasks/{schedule_id}/run`: Manually dispatches an immediate run of a scheduled task.
- `POST /v1/scheduled-tasks/evaluate`: Manually triggers evaluation of all scheduled tasks.

---

## Session Vault Governance

- `GET /v1/sessions` (`operator`, `admin`): Lists the newest `storage_state` artifact per session name for the current tenant: `session_name`, `artifact_id`, `task_id`, `cookies_count`, `created_at`, `uri`, `backend`, `status`, `encryption`. Since v1.5.0 every session not already `revoked` is decrypted on listing (one KMS call per session name); one that fails gets `status: "invalid"` and `invalid_reason` (the error text). The route never fails because of one session.
- `POST /v1/sessions/{session_name}/validate` (`operator`, `admin`): Decrypts the newest artifact of that name and returns `{"valid": true, "session_name", "cookies_count", "encryption", "status": "valid"}` or `{"valid": false, "session_name", "error", "status": "invalid"}`; `404` when no such session exists.
- `DELETE /v1/sessions/{session_name}` (`admin`): Marks session credentials as revoked, preventing future reuse; a task with `use_session` naming a revoked session ends `failed` (`VaultError`).

Unencrypted (plaintext) session payloads are rejected; sessions created under `KMS_PROVIDER=vault` before v1.5.0, under `aws` while AWS was unreachable, or under a local key that is not exactly 32 bytes do not decrypt and must be re-created.

---

## Reliability, DLQ & Quarantine

- `GET /v1/reliability`: Retrieves reliability configuration and rate limits.
- `GET /v1/dlq/tasks`: Lists tasks present in the Dead Letter Queue (infrastructure failures after the last attempt; tasks that failed deterministically are not listed).
- `POST /v1/dlq/tasks/{task_id}/replay`: Replays an individual failed DLQ task. Any control command still queued for the task (`ba:control:{task_id}`) is cleared first, so a stale Pause or Abort does not reach the replay. The `queued` status is committed before the message is published; if publishing fails the task returns to `failed` (`task.queue_publish_failed` audit) and the route returns `503`.
- `POST /v1/dlq/tasks/bulk-replay`: Bulk replays a list of failed tasks, committing and publishing each task in turn; a task whose message cannot be published returns to `failed` and is listed in `skipped` with reason `queue_unavailable`.
- `POST /v1/dlq/tasks/{task_id}/quarantine`: Isolates a poisoned task into quarantine.
- `POST /v1/ops/tasks/recover-stuck` (v1.5.1, `operator`, `admin`): runs one stuck-task reaper sweep now, limited to the caller's tenant (the worker's automatic sweep covers all tenants). Response: `{"scanned": int, "requeued": [task ids], "dead_lettered": [task ids], "republished": [task ids]}`. An `executing` task is recovered only when it has been unchanged for `STUCK_TASK_GRACE_SECONDS` and its task lock is free; a `queued` task is republished when unchanged for `STUCK_QUEUED_SECONDS` (or its last publish failed). See `RUNBOOK.md`.

---

## Artifact Storage & Access

### `GET /v1/artifacts/{artifact_id}/content`

Requires `creator`, `approver`, `operator` or `admin` role. Retrieves raw binary content (screenshots, HTML, video, traces). Enforces strict tenant boundaries (`403 artifact tenant mismatch`) and path traversal restrictions.

Artifact types written by the worker: `screenshot`, `html` (end-of-run page capture, also taken once after a deterministic failure), `video`, `trace` (Playwright trace zip, when `metadata.record_trace` is true), and `storage_state` (Session Vault). **A `trace` artifact returns `403` unless the actor has role `operator` or `admin`**: traces are unredacted (they contain page content and typed values).

---

## RBAC Matrix (selected endpoints)

| Endpoint | creator | approver | operator | admin |
| :--- | :---: | :---: | :---: | :---: |
| `POST /v1/tasks`, `POST /v1/tasks/matrix` | ✓ | | | ✓ |
| `POST /v1/tasks/{id}/approve` | | ✓ | | ✓ |
| `GET /v1/tasks/{id}/audit`, `GET /v1/tasks/{id}/replay` | | ✓ | ✓ | ✓ |
| `POST /v1/tasks/{id}/{pause,interact,resume,abort}` | | | ✓ | ✓ |
| `PATCH /v1/scheduled-tasks/{id}` (any field) | ✓ | | | ✓ |
| `PATCH /v1/scheduled-tasks/{id}` (`is_active` only) | ✓ | | ✓ | ✓ |
| `GET /v1/tasks/{id}/live-frame`, `POST /v1/tasks/{id}/live-stream/ticket` | ✓ | ✓ | ✓ | ✓ |
| `GET /v1/tasks/{id}/action-approval` | | ✓ | ✓ | ✓ |
| `POST /v1/tasks/{id}/action-approval/{request_id}` | | ✓ | | ✓ |
| `POST /v1/ops/tasks/recover-stuck`, `GET /v1/ops/dlp/status` | | | ✓ | ✓ |
| `GET /v1/artifacts/{id}/content` (non-trace) | ✓ | ✓ | ✓ | ✓ |
| `GET /v1/artifacts/{id}/content` (`trace`) | | | ✓ | ✓ |
| `GET /v1/sessions`, `POST /v1/sessions/{name}/validate` | | | ✓ | ✓ |
| `DELETE /v1/sessions/{name}` | | | | ✓ |
| `GET /v1/ops/readiness`, `GET /v1/ops/kms/status`, `GET /metrics`, `POST /v1/ops/alerts/test-dispatch` | | | ✓ | ✓ |
| `POST /v1/ops/federation/re-election` | | | | ✓ |
