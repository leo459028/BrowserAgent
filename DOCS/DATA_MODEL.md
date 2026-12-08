# Data Model Specification

The database models are implemented using SQLAlchemy in [src/browser_agent/models.py](../src/browser_agent/models.py). Database schema migrations are managed via Alembic (up to `0004_v14_federation_and_matrix`), defining the `cluster_nodes` table, extended `tasks` execution columns (`browser_engine`, `matrix_id`, `human_intervened`, `dlp_masked`), `scheduled_tasks` scheduler table, and cryptographic `task_artifacts` governance.

---

## Seeded Local Developer Identities

`scripts/bootstrap.py` provisions deterministic local development tenants and user roles:

| Role | Email | UUID |
| :--- | :--- | :--- |
| **admin** | `ops@example.com` | `00000000-0000-0000-0000-000000000002` |
| **creator** | `creator@example.com` | `00000000-0000-0000-0000-000000000003` |
| **approver** | `approver@example.com` | `00000000-0000-0000-0000-000000000004` |
| **operator** | `operator@example.com` | `00000000-0000-0000-0000-000000000005` |

Default Tenant UUID: `00000000-0000-0000-0000-000000000001`

---

## Tasks Table (`tasks`) Extended Schema

| Column | Type | Description |
| :--- | :--- | :--- |
| `id` | UUID (PK) | Unique task identifier. |
| `tenant_id` | UUID (FK) | Scoped tenant identifier. |
| `title` | Text | Human-readable title of the task. |
| `instructions` | Text | Autonomous natural language instructions for the browser agent. |
| `status` | Text | Task status (`created`, `pending_approval`, `blocked`, `queued`, `executing`, `completed`, `review`, `failed`, `aborted`). |
| `risk_level` | Text | Evaluated risk tier (`low`, `medium`, `high`, `critical`). |
| `priority` | Integer | Priority weighting (`>0` high, `0` default, `<0` batch). |
| `browser_engine` | Text | Browser engine used for execution: `chromium`, `firefox`, or `webkit`. |
| `matrix_id` | Text (Nullable) | Correlation identifier linking multi-browser matrix runs. |
| `human_intervened` | Boolean | Flag indicating whether a human operator paused or interacted with the session. |
| `dlp_masked` | Boolean | True when the session ran with DLP mask selectors (set on completion). |
| `correlation_id` | Text (Nullable) | Request correlation identifier propagated to audits and events. |
| `started_at` / `completed_at` | DateTime (UTC, Nullable) | Execution start (status `executing`) and terminal timestamps. |
| `scheduled_task_id` | UUID (FK, Nullable) | Foreign key pointing to the originating Cron schedule if triggered automatically. |
| `metadata_` | JSON | Complete execution plan, evaluations, DLQ states, and telemetry metadata. |
| `created_by` | UUID (FK) | Creator actor identifier. |
| `approved_by` | UUID (FK, Nullable) | Approver actor identifier. |
| `created_at` | DateTime (UTC) | Creation timestamp. |
| `updated_at` | DateTime (UTC) | Last state transition timestamp. |

---

## Cluster Nodes Table (`cluster_nodes`)

Optional persistence for the federation registry. `ClusterFederationManager` keeps the authoritative node state in the API process memory and mirrors it here when a database session is passed (there is no Redis lease). Columns as in `models.ClusterNode`:

| Column | Type | Description |
| :--- | :--- | :--- |
| `id` | Text (PK) | Node identifier (e.g., `cluster-node-tokyo-01`). |
| `region` | Text | Geographic or cloud region label (default `default`). |
| `is_leader` | Boolean | True if the node currently holds the scheduling leader flag (default `false`). |
| `status` | Text | Liveness status (default `healthy`). |
| `last_heartbeat_at` | DateTime (UTC) | Timestamp of the most recent heartbeat. |
| `active_schedules_count` | Integer | Count of active schedules managed by this node (default `0`). |
| `metadata` | JSON | Node runtime metrics (mapped as `metadata_`). |
| `created_at` | DateTime (UTC) | Initial registration timestamp. |
| `updated_at` | DateTime (UTC) | Timestamp of last node modification. |

--- | :--- | :--- |
| `id` | UUID (PK) | Unique record identifier. |
| `node_id` | Text (Unique) | Human-readable cluster node identifier (e.g., `cluster-node-tokyo-01`). |
| `region` | Text | Geographic or cloud region label (e.g., `ap-northeast-1`). |
| `status` | Text | Liveness status (`online`, `degraded`, `offline`). |
| `is_leader` | Boolean | True if node currently holds the active scheduling leader lease. |
| `active_schedules_count` | Integer | Count of currently active schedules managed by this node. |
| `last_heartbeat` | DateTime (UTC) | Timestamp of the most recent heartbeat ping. |
| `metadata_` | JSON | Node runtime metrics (CPU, memory, pool capacity). |
| `created_at` | DateTime (UTC) | Initial registration timestamp. |
| `updated_at` | DateTime (UTC) | Timestamp of last node modification. |

---

## Scheduled Tasks Table (`scheduled_tasks`)

Maintains automated recurring browser inspection schedules:

| Column | Type | Description |
| :--- | :--- | :--- |
| `id` | UUID (PK) | Schedule identifier. |
| `tenant_id` | UUID (FK) | Scoped tenant identifier. |
| `name` | Text | Descriptive schedule name. |
| `cron_expression` | Text | Standard 5-field Cron expression (e.g., `0 9 * * *`). |
| `concurrency_policy` | Text | Reentrancy guard: `skip` (skips if prior run is unfinished) or `allow`. |
| `is_active` | Boolean | Master switch enabling or pausing schedule execution. |
| `task_template` | JSON | Template payload used to instantiate recurring task instances. |
| `last_run_at` | DateTime (UTC) | Timestamp of last dispatch. |
| `next_run_at` | DateTime (UTC) | Computed next run timestamp. |
| `created_by` | UUID (FK) | Creator actor identifier. |
| `created_at` | DateTime (UTC) | Creation timestamp. |
| `updated_at` | DateTime (UTC) | Last modification timestamp. |

---

## Task Metadata Specification

Stored in `tasks.metadata_`:

- `policy`: Policy evaluation verdict and reasoning.
- `planner`: Plan generation metadata: `version`, `valid`, `source` (`caller` for a caller-supplied plan, `heuristic` / `fallback` otherwise), `validation_errors`, `fallback_used`, `fallback_source`, plus resolved skill capabilities.
- `plan`: Detailed browser interaction steps (caller-supplied plans are stored as given, in plaintext: never put credentials in a plan).
- `start_url`, `browser_engine`, `record_video`, `record_trace`, `save_session_as`, `use_session`: execution inputs read by the worker.
- `browser_result`: Final navigation URL, page title, and observation summaries.
- `evaluation`: Verdict score, evaluation rule results, and safety compliance checks.
- `reliability`: Idempotency token, `attempt` (the attempt number of the latest run, set when execution starts), and DLQ state (`reliability.dlq`). v1.5.1 run ownership and recovery keys are listed below.
- `plan` steps may carry `require_approval`, `secret` and (on `wait_for`) `timeout_ms` (v1.5.1, see `API.md`).
- `error`: Set when the task fails: `{"type", "message", "step_no"}` `type` is the class name of the underlying error: the Playwright error for a failed action (e.g., `TimeoutError` for a selector that never appears, `Error` for a strict-mode violation), otherwise `NavigationBlocked`, `PolicyDenied`, `VaultError`, `PlanValidationError`, and since v1.5.1 `ApprovalDenied` (an approver pressed **Deny Action**) or `ApprovalTimeout` (no decision within `ACTION_APPROVAL_TIMEOUT_SECONDS`). A task recovered too often ends `failed` with DLQ error type `WorkerLost`.
- `dlp`: Written on completion: `{"enabled": bool, "mask": "context_init_script", "mask_selectors_count": int, "redact_tokens": bool}`.
- `remote_takeover`: `{"intervened": true, "interventions": [{"operator", "duration_seconds", "resumed_at"}], "human_actions": int}` when an operator paused or acted.
- `self_healing`: `{"healed_count": int, "details": [...]}` when a selector was healed.
- `human_intervened`, `dlp_masked`, `matrix_id`: mirrors of the task columns.
- `video_artifact_id`: Storage artifact reference for full-session WebM video recordings.
- `trace_context`: `{"trace_id": "...", "span_id": "..."}` for distributed trace correlation.
- `priority_queue`: Kafka topic destination (`agent.tasks.high`, `queued`, `batch`).
- `aborted`: Boolean indicating the execution was halted (operator abort or pause timeout).
- `abort_reason`: The abort reason recorded by the session.

### `reliability` run ownership and recovery keys (v1.5.1)

| Key | Written by | Meaning |
| :--- | :--- | :--- |
| `reliability.run_id` | runner, when it moves the task to `executing` | Fencing token of the current run (random hex). Every later write of that run (step rows, audit sink, final status) first checks the task still carries it; a mismatch drops the write and audits `task.stale_run_discarded`. The reaper removes it when it recovers the task. |
| `reliability.recovered_count` | reaper | How many times the task was recovered after its worker died. At `MAX_TASK_RETRIES` the next recovery sends it to the DLQ instead. A DLQ replay removes it (and `recovery_pending`), so the replayed task starts with a fresh recovery budget. |
| `reliability.last_recovered_at` | reaper | ISO 8601 time of the last recovery. |
| `reliability.recovery_pending` | reaper (set), worker (cleared) | `true` between a recovery and the worker that picks the task up; that worker clears it and numbers its attempts from `reliability.attempt + 1`. A DLQ replay does not set it (attempts restart at 1). |
| `reliability.publish_failed` | reaper | `true` when the reaper could not publish the queue message; the next sweep republishes the task and clears it. |
| `reliability.last_republished_at` | reaper | ISO 8601 time the reaper last republished a stale `queued` task (at most once per `STUCK_QUEUED_SECONDS`). |

```json
{
  "reliability": {
    "attempt": 2,
    "run_id": "9b2f4c1e0a7d4e8f9c3b5a6d7e8f9012",
    "recovered_count": 1,
    "last_recovered_at": "2026-12-09T08:15:02.118204+00:00"
  }
}
```

### Dead Letter Queue (DLQ) Metadata Example:
```json
{
  "reliability": {
    "dlq": {
      "status": "pending",
      "topic": "agent.tasks.dlq",
      "worker_id": "worker-local",
      "attempts": 2,
      "error": {
        "type": "RuntimeError",
        "message": "Target browser element unreachable"
      }
    },
    "replay": {
      "count": 1,
      "last_replayed_by": "operator@example.com"
    }
  }
}
```

---

## Task Steps Table (`task_steps`)

Since v1.5.0 the worker creates one row per plan step when execution starts and updates it live from the session's events. Each retry adds a new set of rows; the replay API shows the latest attempt (`latest_attempt_steps`). Row `status` moves `created` → `running` → `completed` / `failed`; `started_at`, `completed_at` and `error_message` are set from the events.

`output_data` contract:

| Key | When | Meaning |
| :--- | :--- | :--- |
| `attempt` | always | Attempt number of the run that created the row. |
| `span_id` | once requested | Span id of the step's `browser.step:<action>` span. |
| `duration_ms` | completed / failed | Measured duration of the action (Windows clock resolution is ~15.6 ms). |
| `value` | completed | Action result, e.g., extracted text. |
| `screenshot_artifact_id` | screenshot step only | The screenshot this step's own action produced; other steps have none. |
| `dom_summary` | after the step | `URL: <current url>`. |
| `browser_engine` | after the step | Engine of the session. |
| `self_healed`, `self_healing` | healed step | `true` and the resolver's healing record. |
| `error`, `error_type` | failed step | Redacted error text and class. |
| `approval` | step flagged for approval (v1.5.1) | `{"status": "pending"}` while waiting, then `{"status": "approved" \| "denied" \| "timed_out", "approver", "reason"}`. A denied or timed-out step is `failed` with the reason as `error_message`. Shown in Visual Step Replay as `Approval: <status> by <approver> — <reason>`. |

A step left `created` or `running` by a worker that died is marked `failed` with `error_message` `worker_lost` when the reaper recovers the task (v1.5.1).

```json
{
  "attempt": 1,
  "span_id": "e2a1b3c4d5f67890",
  "duration_ms": 124.5,
  "value": null,
  "screenshot_artifact_id": "00000000-0000-0000-0000-000000000099",
  "dom_summary": "URL: https://example.com/",
  "browser_engine": "chromium"
}
```

---

## Redis Keys (v1.5.1 additions)

With `RELIABILITY_STORE=redis` (in-process equivalents otherwise). No database table or migration was added in v1.5.1.

| Key | Type | Writer → reader | Lifetime |
| :--- | :--- | :--- | :--- |
| `ba:ws-ticket:{ticket}` | string (JSON `task_id`, `tenant_id`, `email`) | `POST .../live-stream/ticket` → WebSocket handshake (`GETDEL`, single use) | `EX LIVE_STREAM_TICKET_TTL_SECONDS` (30) |
| `ba:approval:pending:{task_id}` | string (JSON redacted pending record) | worker approval gate → `GET .../action-approval` | `ACTION_APPROVAL_TIMEOUT_SECONDS` + 60 s; deleted after the decision or the timeout |
| `ba:approval:decision:{task_id}:{request_id}` | list | `POST .../action-approval/{request_id}` and abort → worker gate (`BLPOP`) | `EX 600` |
| `ba:approval:decided:{task_id}:{request_id}` | string (`SET NX`) | first decision, or the gate when it stops waiting → later decisions refused (`409`) | `EX 600` |
| `lock:reaper:sweep` | string (lock owner) | the worker that won the sweep | `EX STUCK_TASK_SWEEP_INTERVAL_SECONDS` |
| `lock:task:{task_id}` | string (lock owner) | worker (`<WORKER_SERVICE_ID>:<12 hex>`, unique per process, renewed every TTL/3) or the reaper while it recovers a task | `EX TASK_LOCK_TTL_SECONDS` (reaper: 30 s) |

---

## Artifact Governance Specification

The `ArtifactStore` handles multi-media payloads:
1. **Screenshot**: `artifact_type="screenshot"`, linked to its step (`step_id`).
2. **HTML DOM Snapshot**: `artifact_type="html"`, end-of-run page capture (also once after a deterministic failure).
3. **WebM Video Recording**: `artifact_type="video"`, `video/webm`.
4. **Playwright Trace**: `artifact_type="trace"`, `application/zip`, only when `metadata.record_trace` is true. Traces are never redacted (`metadata.unredacted: true`, `redaction.status: "not_applied"`); downloading one requires `operator` or `admin`.
5. **Session Vault Credentials**: `artifact_type="storage_state"`, encrypted storage state (`.enc`).

Artifact `metadata` written by the worker: `content_type`, `media_type`, `size_bytes`, `backend`, `retention`, `unredacted`, `redaction`, `attempt`.

### Session Artifact Metadata (KMS Envelope Encryption):
```json
{
  "session_name": "portal_admin_session",
  "cookies_count": 5,
  "backend": "s3",
  "encryption": {
    "encrypted": true,
    "algorithm": "AES-256-GCM",
    "kms_provider": "local",
    "kms_key_id": "local-kek-v1",
    "encrypted_dek": "b64_encrypted_data_encryption_key_==",
    "aad_tenant_bound": true,
    "version": "..."
  }
}
```

The stored blob is `nonce (12 bytes) + AES-GCM ciphertext`, with the tenant id as AAD. `status` is absent (valid) or `"revoked"` after `DELETE /v1/sessions/{name}`. `GET /v1/sessions` reports `status: "invalid"` with `invalid_reason` for a session that no longer decrypts (not stored). Metadata without `encryption.encrypted: true` is rejected.

---

## Standardized Audit Events

The `audit_logs` table records an append-only timeline of operational events:

| Event Type | Description |
| :--- | :--- |
| `task.created` | Automation task submitted. |
| `task.pending_approval` / `task.blocked` | Policy result at submission. |
| `task.approved` / `task.queued` | Approval and dispatch to a priority topic. |
| `task.plan_fallback_used` | The planner's plan was invalid and the deterministic fallback was used (never for caller plans). |
| `task.skill_resolution` | SkillHub capability resolution result. |
| `task.execution_started` | Worker started a run (`attempt` in the payload). |
| `guard.<event type>` | Every `browser_guard` session event (v1.5.0), redacted, with `seq`, `session_id`, `attempt`, `correlation_id`, `step_no`. E.g. `guard.session.started`, `guard.action.requested`, `guard.action.decided`, `guard.action.completed`, `guard.action.failed`, `guard.action.healed`, `guard.navigation.blocked`, `guard.control.paused`, `guard.control.resumed`, `guard.control.aborted`, `guard.human.action`, `guard.session.ended`. |
| `task.artifact_written` | Screenshot, HTML, video, trace or session written to store. |
| `task.evaluated` | Evaluation result (score 0, verdict `fail` for a failed run). |
| `task.completed` / `task.review_required` | Final status after a successful run. |
| `task.failed` | Task failed (deterministic failure, or infrastructure failure after the last attempt). |
| `task.dlq` | Task published to the DLQ. |
| `task.self_healed` | Broken DOM selector recovered via heuristic cascade. |
| `task.human_intervened` | An operator paused or acted during the run. |
| `task.abort_requested` / `task.aborted` | Abort requested through the API; task ended `aborted`. |
| `task.paused_for_hitl` / `task.resumed_from_hitl` | Operator pause and resume requests. |
| `task.dlq_replayed` | Failed DLQ task requeued for execution. |
| `task.dlq_quarantined` | Poisoned task isolated from bulk retry flows. |
| `task.recovered` | (v1.5.1) The reaper re-queued a task whose worker died (`payload`: `recovered_count`, `lost_run_id`, `attempt`, `steps_failed`, `reaper`, `correlation_id`); actor `service:reaper` or, for the manual route, the operator's email. |
| `task.stale_run_discarded` | (v1.5.1) A run lost the task (`payload.reason` `lock_lost` or `superseded`, `run_id`, `attempt`); its writes were dropped. |
| `task.live_stream_denied` | (v1.5.1) A live-stream WebSocket was refused with `4401` (`payload.reason`: `origin`, `ticket_missing`, `ticket_invalid`, `ticket_task_mismatch`; `origin` for an origin refusal). The ticket value is never recorded. |
| `task.action_approved` / `task.action_denied` | (v1.5.1) An approver decided a pending action (`payload.request_id`, `payload.reason`). |
| `task.queue_publish_failed` | The queue message for an approve or DLQ replay could not be published after the commit; the task returned to `pending_approval` / `failed` (`payload.error`, `payload.reverted_to`). |
| `scheduled_task.created` / `scheduled_task.updated` | Cron schedule registered or modified. |
| `scheduled_task.triggered` / `scheduled_task.manual_triggered` / `scheduled_task.skipped` | Cron dispatcher run, **Run Now**, or a run skipped: by the concurrency policy (`reason` `concurrency_skip_active_task_exists`) or because the stored plan no longer validates (`reason` `invalid_plan`, with `errors`; v1.5.1). |
| `session.revoked` | Browser credentials marked revoked in vault. |
| `alert.dispatched` | Outbound test notification sent to the alert webhook. |
