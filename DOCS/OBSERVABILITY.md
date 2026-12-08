# Observability & Alerting Architecture

BrowserAgent provides comprehensive observability across the lifecycle of browser automation, distributed tracing, operational alerting, and agent safety telemetry.

---

## Operations & Health Check Endpoints

| Endpoint | Access Level | Description |
| :--- | :--- | :--- |
| `GET /healthz` | Public | Liveness probe verifying the API process is alive. |
| `GET /readyz` | Public | Database readiness probe plus configuration checks: `checks.allowlist`, `checks.kms`; status `ready` or `degraded` with `warnings`. |
| `GET /v1/ops/readiness` | Operator / Admin | Comprehensive readiness diagnostic covering PostgreSQL, Kafka, Redis, S3, OIDC, and OTLP. |
| `GET /v1/ops/alerts` | Operator / Admin | Real-time evaluation of 7 operational reliability rules. |
| `GET /v1/ops/kms/status` | Operator / Admin | Real data-key round trip against the configured KMS provider: `status` `active` or `unavailable` (with `error`); never a 500. |
| `GET /v1/ops/queues` | Operator / Admin | Real-time queue depths across priority topics (`high`, `queued`, `batch`) and worker pool bindings. |
| `GET /v1/ops/dlp/status` | Operator / Admin | DLP settings, regex rule names and `masked_tasks_count` (tasks of the tenant with `dlp_masked = true`, v1.5.1). |
| `POST /v1/ops/tasks/recover-stuck` | Operator / Admin | (v1.5.1) One stuck-task reaper sweep for the caller's tenant: `scanned`, `requeued`, `dead_lettered`, `republished`. |
| `GET /v1/ops/federation/nodes` | Operator / Admin | Multi-cluster federation topology, node heartbeats, and leader lease status. |
| `POST /v1/ops/federation/heartbeat` | Operator / Admin | Periodic node heartbeat registration and active schedule counters. |
| `POST /v1/ops/federation/re-election` | Admin | Manually triggers leadership re-election for disaster recovery drills. |
| `POST /v1/tasks/{id}/pause` | Operator / Admin | Suspends autonomous execution and switches to interactive HITL mode. |
| `POST /v1/tasks/{id}/interact` | Operator / Admin | Injects mouse click, text type, or key press actions into the live browser instance. |
| `POST /v1/tasks/{id}/resume` | Operator / Admin | Resumes automation and logs human intervention audit duration. |
| `POST /v1/tasks/matrix` | Creator / Admin | Dispatches concurrent multi-engine tasks across Chromium, Firefox, and WebKit. |
| `GET /v1/tasks/matrix/{matrix_id}` | Authenticated | Aggregated cross-engine status, execution times, verdicts, and screenshots. |
| `GET /v1/ops/traces/{trace_id}` | Operator / Admin | End-to-end distributed trace inspector returning hierarchical span call graphs. |
| `GET /v1/ops/otlp/status` | Operator / Admin | Reports OpenTelemetry OTLP Batch Span Exporter telemetry metrics. |
| `POST /v1/ops/otlp/flush` | Admin | Immediately flushes all buffered trace spans to external OTLP collectors. |
| `POST /v1/ops/alerts/test-dispatch` | Operator / Admin | Dispatches an immediate test alert to Slack/Discord webhooks. |
| `POST /v1/tasks/{task_id}/live-stream/ticket` | Creator / Approver / Operator / Admin (own tenant) | (v1.5.1) Single-use ticket for the live-stream socket, `expires_in` 30 s. |
| `WS /v1/tasks/{task_id}/live-stream?ticket=` | Ticket + Origin check (v1.5.1) | JPEG frames from the worker's session: one per action, one per second while paused. Refusals close with `4401` and audit `task.live_stream_denied`. |
| `GET /v1/tasks/{task_id}/action-approval` | Approver / Operator / Admin | (v1.5.1) The redacted action waiting for approval, or `{"pending": false}`. |
| `POST /v1/sessions/{session_name}/validate`| Operator / Admin | Performs cryptographic decryption round-trip verifying stored credential integrity. |
| `GET /metrics` | Operator / Admin | Prometheus-formatted metrics scrape endpoint. |

---

## Prometheus Operational Metrics

Exposed via `GET /metrics`:

- `browser_agent_tasks_created_total`: Total automation tasks created, partitioned by risk tier and engine.
- `browser_agent_tasks_executed_total`: Total task execution attempts.
- `browser_agent_tasks_failed_total`: Total failed tasks.
- `browser_agent_tasks_dlq_total`: Counter of tasks routed to the Dead Letter Queue.
- `browser_agent_task_duration_seconds`: Histogram of browser execution latencies.
- `browser_agent_http_requests_total`: Total incoming HTTP requests partitioned by path and status code.
- `browser_agent_http_request_duration_seconds`: HTTP request latency histogram.
- `browser_agent_auth_failures_total`: Total authentication/authorization rejections.
- `browser_agent_production_readiness`: Gauge indicating production hardening compliance (1 = ready, 0 = degraded/not ready).
- `browser_agent_tasks_recovered_total{outcome}` (v1.5.1): tasks handled by the stuck-task reaper; `outcome` is `requeued` (worker lost, task back to `queued`), `dead_lettered` (recovery limit `MAX_TASK_RETRIES` reached, task to the DLQ; also counted in `browser_agent_tasks_dlq_total`) or `republished` (stale `queued` task republished). Counted in the process that ran the sweep: the worker for automatic sweeps, the API for **Recover Stuck Tasks**.

---

## Multi-Priority Queues Telemetry

Monitored in real time via `GET /v1/ops/queues`:
- **Queue Depths**: Live monitoring of unconsumed backlogs across `agent.tasks.high`, `agent.tasks.queued`, and `agent.tasks.batch`.
- **Traffic Routing Counters**: Cumulative counts for `high_priority_routed`, `normal_priority_routed`, and `batch_priority_routed`.
- **Worker Pool Subscriptions**: Active worker pool identifier (`WORKER_POOL`) and list of subscribed Kafka topics.

---

## Per-Step Spans and the `guard.*` Audit Trail (v1.5.0)

- **Per-step spans**: for every plan step the worker's event sink records a span `browser.step:<action>` (service `browser-agent-worker`) in the task's trace, with the **measured** `duration_ms` of the action, status `ok` or `error`, and attributes `task_id`, `step_no`, `action_type`, `target`, `attempt`, `self_healed`. The step row's `output_data.span_id` is the span id. Durations come from the core's per-action timing (on Windows the clock resolution is ~15.6 ms, so very short actions may show 0 or 15–16 ms).
- **`guard.*` audit trail**: every `browser_guard` session event is written to `audit_logs` as `guard.<event type>` (e.g., `guard.action.requested`, `guard.action.completed`, `guard.action.failed`, `guard.navigation.blocked`, `guard.control.paused`, `guard.human.action`, `guard.session.ended`) with the redacted payload, gapless `seq`, `session_id`, `attempt`, `correlation_id` and `step_no`. If the audit store cannot be written, the action does not run (`AuditUnavailable`, an infrastructure error that is retried).

## Reliability, Approval and Live-Stream Audit Actions (v1.5.1)

| Audit action | Actor | Payload | Meaning |
| :--- | :--- | :--- | :--- |
| `task.recovered` | `service:reaper` (automatic) or the operator (manual route) | `recovered_count`, `lost_run_id`, `attempt`, `steps_failed`, `reaper`, `correlation_id` | A task whose worker died was returned to `queued`. |
| `task.stale_run_discarded` | `service:<WORKER_SERVICE_ID>` | `run_id`, `attempt`, `reason` (`lock_lost` / `superseded`) | A run that lost the task dropped its writes. |
| `task.live_stream_denied` | the ticket's email, if a ticket was consumed | `reason` (`origin`, `ticket_missing`, `ticket_invalid`, `ticket_task_mismatch`), `origin` | A live-stream socket was refused (`4401`). |
| `task.action_approved` / `task.action_denied` | the approver | `request_id`, `reason` | Decision on a pending action. |

The session's own events stay in the `guard.*` trail: `guard.approval.requested` and `guard.approval.resolved` (with `approved`, `approver`, `reason`, `timed_out`) bracket every action-level approval, and the live channel carries `approval_state` events that refresh the **Action Approval** panel. Uvicorn access and error log lines redact `ticket=` query values (`ticket=[REDACTED]`).

## Live Stream & Takeover Telemetry

- **Frames**: the session's frame sink publishes a JPEG frame after every action and once per second while paused (`paused: true`, `action: "human_takeover"`). With `RELIABILITY_STORE=redis` frames go to the pub/sub channel `ba:live:{task_id}` and the latest one to `ba:live:latest:{task_id}` (600 s), so the API container serves them to `WS /v1/tasks/{id}/live-stream` (ticket required since v1.5.1) and `GET /v1/tasks/{id}/live-frame`.
- **Events**: the API publishes `takeover_state` (pause / resume) and `aborted` events on the same channel.
- A failed frame publish is logged by the worker and never fails the task.

---

## Selector Self-Healing Telemetry

- **Self-Healing Flag**: Tasks and steps recovering via the 3-tier fallback cascade are marked with `self_healed: true`.
- **Audit Trails**: Each heal is recorded as `guard.action.healed` (bound to its step); on completion the runner writes `task.self_healed` with `healed_count` and `healed_steps`. Threshold: `SELF_HEALING_THRESHOLD` (default 0.65).
- **Operations Console Badge**: Visualized with a `⚡ Healed` badge on the step tab and `⚡ Self-Healed` in the step viewer.

---

## KMS Envelope Encryption Health

Exposed via `GET /v1/ops/kms/status` (a real generate-then-decrypt data-key round trip):
- `status`: `active` or `unavailable`; `error` carries the provider error text when unavailable.
- Active KMS driver (`local`, `aws`, `vault`) and `key_id`.
- Driver details: `algorithm` / `key_length_bits` (local), `region` (aws), `vault_addr` (vault).
- `/readyz` adds `checks.kms` without any network call (local key length; aws/vault point here).

---

## Distributed Tracing & W3C Context Propagation

1. **Context Propagation**:
   - The API middleware extracts or creates W3C `traceparent` headers (`00-{trace_id}-{span_id}-{flags}`), echoing them back in HTTP response headers alongside `X-Correlation-ID`.
   - Injected into Kafka event payloads under `trace_context`.
   - Workers resume the trace context, creating child execution spans.
2. **Span Lifecycle**:
   - Tracks `trace_id`, `span_id`, `parent_span_id`, `name`, `service_name`, timestamps, duration, status, and custom attributes.
3. **Trace Inspector**:
   - The Operations Center queries `GET /v1/ops/traces/{trace_id}`, merging in-memory trace buffers and database step records into a unified span tree.

---

## OpenTelemetry OTLP Streaming

The `OtlpBatchSpanExporter` continuously exports trace telemetry:
- **Protocol**: Standard OTLP HTTP/JSON format (`POST /v1/traces`), fully compatible with Jaeger, Grafana Tempo, Datadog Agent, and OpenTelemetry Collector.
- **Asynchronous Batching**: Enqueues spans in memory and flushes in batches upon reaching the exporter batch size (50 spans, not configurable by environment) or flush timeout.
- **Queue Overflow Protection**: Ring buffer ceiling (default: 2,000 spans). If the downstream APM collector becomes unreachable, excess spans are safely dropped to prevent memory leaks or process crashes.
- **Management API**: Query status via `GET /v1/ops/otlp/status` or force immediate evacuation with `POST /v1/ops/otlp/flush`.

---

## Production Alerting Center (7 Operational Rules)

Evaluated in real time via `GET /v1/ops/alerts`:

| Rule ID | Severity | Evaluation Condition | Recommended Remediation |
| :--- | :--- | :--- | :--- |
| `dlq_backlog_critical` | Critical | DLQ backlog >= 5 failed tasks | Inspect worker error logs and replay or quarantine tasks. |
| `task_failure_rate_warning` | Warning | Recent task failure rate >= 30% | Verify target website accessibility or locator changes. |
| `pending_approval_backlog_info` | Info | Pending approval tasks >= 10 | Prompt designated Approvers to review pending workflows. |
| `worker_liveness_critical` | Critical | Time since last task execution > 15m (with queue backlog) | Check worker container health and Kafka connectivity. |
| `db_latency_warning` | Warning | Database ping latency > 200ms | Inspect PostgreSQL host CPU/memory and connection pool. |
| `reliability_memory_fallback_warning` | Warning | Production environment running in-memory reliability store | Switch `RELIABILITY_STORE` to `redis`. |
| `webhook_unconfigured_info` | Info | External alert webhook URL not configured | Configure `ALERT_WEBHOOK_URL` to enable outbound alerts. |

- **Non-blocking Webhooks**: Warning and Critical alerts trigger asynchronous background HTTP dispatches to Slack/Discord webhooks with a 3-second timeout.
- **Channel Verification**: Operators can test webhook delivery at any time via `POST /v1/ops/alerts/test-dispatch`.

---

## Visual Step Replay & Video Playback

Endpoints `GET /v1/tasks/{task_id}/replay` and `GET /v1/tasks/{task_id}/video` provide comprehensive reproducibility:
- **Step Navigation Tabs**: Step-by-step tabs (Step 1, Step 2, ...) in the Operations Center.
- **Interactive Previews**: Displays step type, status, duration in milliseconds, associated span ID, DOM summary, and screenshot thumbnails.
- **Full-Motion WebM Video**: Native HTML5 player streaming full-screen browser recordings directly from `/v1/tasks/{task_id}/video`.

---

## Human-in-the-Loop (HITL) Observability

- **State Badges**: Takeover pill `AUTO` / `PAUSED (HITL)`; live pill `STANDBY` while no task is executing, `ABORTED` after an abort.
- **Intervention Auditing**:
  - `task.human_intervened = True` marks tasks requiring human assistance.
  - Audit logs record operator email, pause reason, pause timestamp, resume timestamp, and total intervention duration (`duration_seconds`).
  - Every individual mouse click (coordinates X, Y), typed text (as `[SECRET]` plus length) or key press is audited as `guard.human.action`.

---

## Cross-Browser Matrix Observability

- **Unified Dashboard**: Aggregated cross-engine status queried via `GET /v1/tasks/matrix/{matrix_id}`.
- **Metrics Comparison Matrix**:
  - Side-by-side execution duration (ms) across Chromium, Firefox, and WebKit.
  - Verdict scores (`pass` / `fail`) under identical verification conditions.
  - Identification of engine-specific DOM self-healing triggers or rendering anomalies.

---

## Zero-Trust DLP & Federation Observability

- **DLP Status**: `GET /v1/ops/dlp/status` reports the DLP settings, the active regex rule names and `masked_tasks_count`, the number of tasks of the caller's tenant with `tasks.dlp_masked = true` (read from the database). The Operations Center shows it as `Masked tasks` and in the badge `DLP: Shielded (<n>)`. (v1.5.0 reported `masked_elements_count` / `redacted_strings_count`, which nothing drove; both were removed in v1.5.1.)
- **DLP Task Flag**: Persisted with `task.dlp_masked = True` and `metadata.dlp` (`enabled`, `mask: "context_init_script"`, `mask_selectors_count`, `redact_tokens`).
- **Cluster Topology**: `GET /v1/ops/federation/nodes` monitors node heartbeats, active schedule distributions, and leader lease expirations across geographic regions.
