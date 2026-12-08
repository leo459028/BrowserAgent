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

> **Plans are stored in plaintext** (in `tasks.metadata.plan`, step `input_data` and audit logs). Never put passwords, tokens or other credentials in a plan; log in by human takeover and reuse the session through the Session Vault (`save_session_as` / `use_session`).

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

Since v1.5.0 every `browser_guard` session event is audited as `guard.<event type>` with the redacted event payload plus `seq`, `session_id`, `attempt`, `correlation_id` and, when bound to a step, `step_no`. Common actions: `guard.session.started`, `guard.action.requested`, `guard.action.decided`, `guard.action.completed`, `guard.action.failed`, `guard.action.healed`, `guard.navigation.blocked`, `guard.control.paused`, `guard.control.resumed`, `guard.control.aborted`, `guard.human.action`, `guard.approval.requested`, `guard.approval.resolved`, `guard.budget.exceeded`, `guard.raw.accessed`, `guard.session.ended`. Artifact writes are audited as `task.artifact_written`. Platform actions remain: `task.created`, `task.pending_approval`, `task.blocked`, `task.approved`, `task.queued`, `task.plan_fallback_used`, `task.skill_resolution`, `task.execution_started`, `task.evaluated`, `task.completed`, `task.review_required`, `task.failed`, `task.aborted`, `task.self_healed`, `task.human_intervened`, `task.abort_requested`, `task.paused_for_hitl`, `task.resumed_from_hitl`, `task.dlq`, `task.dlq_replayed`, `task.dlq_quarantined`, `task.queue_publish_failed`.

### `GET /v1/tasks/{task_id}/replay`

Requires `approver`, `operator`, or `admin` role. Returns visual step replay and video metadata:
- `task_id`: Task identifier.
- `trace_id`: Associated distributed trace ID.
- `video_artifact_id`: Artifact identifier for the full-session WebM video recording.
- `video_url`: Direct video streaming URL (`/v1/tasks/{task_id}/video`).
- `steps_visual`: Steps of the latest attempt: `step_no`, `action_type`, `target`, `status`, `duration_ms` (measured), `span_id`, `screenshot_artifact_id` / `screenshot_url` (only for a step whose own action produced a screenshot, otherwise `null`), `dom_summary`, `error_message`.
- `evaluation_summary`: Verdict evaluation summary.
- `timeline`: Normalized event timeline combining audit entries, steps (each with `attempt`, `input_data`, `output_data`), artifacts and evaluations.

**Step `output_data` keys** (v1.5.0): `attempt`, `span_id`, `duration_ms`, `value` (e.g., extracted text), `screenshot_artifact_id` (screenshot step only), `dom_summary` (`URL: ...`), `browser_engine`, `self_healed` / `self_healing` (when the selector was healed), `error` / `error_type` (failed step).

### `GET /v1/tasks/{task_id}/video`

Requires authenticated actor. Streams the recorded full-motion browser execution video (`video/webm`).

### `WS /v1/tasks/{task_id}/live-stream`

**Not authenticated** (open item, see `SECURITY_AND_POLICY.md`). WebSocket connection providing real-time browser frames from the worker through the live hub (`ba:live:{task_id}` when `RELIABILITY_STORE=redis`):
- Frames: `{"type": "frame", "task_id", "timestamp", "step_no", "action", "url", "data": "data:image/jpeg;base64,...", "paused": bool}`. One frame after every action, and one per second while the task is paused (`action: "human_takeover"`).
- Takeover state events from the API: `{"type": "takeover_state", "paused": bool, "operator", "reason"?}`.
- Abort event: `{"type": "aborted", "reason"}`; the server closes the socket after it.
- If the live hub (Redis) is unreachable the socket is closed with code `1011`.
- The server watches for the client's disconnect and unsubscribes at once, also when no frame is flowing (after the task ended).

### `GET /v1/tasks/{task_id}/live-frame`

Requires `creator`, `approver`, `operator` or `admin` role. Returns the latest frame (`{"task_id", "frame_available": true, ...frame}`) or `{"frame_available": false, "message": "No active live frame"}`. `503 control channel unavailable` when Redis is unreachable.

### `POST /v1/tasks/{task_id}/abort`

Requires `operator` or `admin` role. Online cancellation of an executing task. The command is sent through the control channel (`ba:control:{task_id}`); the worker's session applies it at the start of its next step (an action already running, including a `wait`, is not interrupted), records `task.aborted` and sets the status to `aborted`. Response: `{"aborted": true, "task_id", "message"}`.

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

Requires `operator` or `admin` role. Reports active DLP masking rules, regex sanitizers, and status:

**Response**:
```json
{
  "status": "active",
  "active_rules": [
    "password_kv",
    "bearer_token",
    "jwt_pattern",
    "openai_api_key",
    "aws_access_key",
    "private_key_pem",
    "credit_card"
  ],
  "mask_passwords": true,
  "redact_tokens": true,
  "description": "Zero-Trust DLP applies CSS gaussian blur to sensitive DOM fields and redacts secrets in texts and metadata."
}
```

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
| `GET /v1/tasks/{id}/live-frame` | ✓ | ✓ | ✓ | ✓ |
| `GET /v1/artifacts/{id}/content` (non-trace) | ✓ | ✓ | ✓ | ✓ |
| `GET /v1/artifacts/{id}/content` (`trace`) | | | ✓ | ✓ |
| `GET /v1/sessions`, `POST /v1/sessions/{name}/validate` | | | ✓ | ✓ |
| `DELETE /v1/sessions/{name}` | | | | ✓ |
| `GET /v1/ops/readiness`, `GET /v1/ops/kms/status`, `GET /metrics`, `POST /v1/ops/alerts/test-dispatch` | | | ✓ | ✓ |
| `POST /v1/ops/federation/re-election` | | | | ✓ |
