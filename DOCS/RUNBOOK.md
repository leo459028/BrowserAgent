# Operations Runbook (v1.5.1)

This runbook outlines standard operating procedures for deploying, verifying, monitoring, and troubleshooting BrowserAgent across local Docker Compose, Kubernetes, and Helm environments.

Since v1.5.0 the worker executes every task through the `browser_guard` governed session core. v1.5.1 adds stuck-task recovery, run fencing, live-stream tickets and action-level approval. Read section 0 before upgrading an existing deployment.

---

## 0a. Upgrading to v1.5.1 (Breaking Changes)

- **The live-stream WebSocket needs a ticket.** The Operations Center fetches one automatically (`POST /v1/tasks/{id}/live-stream/ticket`). Any other client that opened `WS /v1/tasks/{id}/live-stream` directly must fetch a ticket first and pass `?ticket=`; without it the socket is closed with `4401`.
- **Behind a Host-rewriting proxy, set `LIVE_STREAM_ALLOWED_ORIGINS`.** With the default (empty) the browser's `Origin` must match the `Host` header the API receives. If the ingress or reverse proxy forwards a different `Host` (e.g. the upstream service name), the live view shows `Live stream not authorised` and the audit shows `task.live_stream_denied` with `reason: origin`. Set `LIVE_STREAM_ALLOWED_ORIGINS=https://<public host>` (Helm `config.liveStreamAllowedOrigins`) or make the proxy preserve `Host`.
- **`GET /v1/ops/dlp/status`**: `masked_elements_count` and `redacted_strings_count` are gone; read `masked_tasks_count` (tasks of the tenant with `dlp_masked = true`).
- New settings with defaults (no change needed): `STUCK_TASK_GRACE_SECONDS=60`, `STUCK_QUEUED_SECONDS=900`, `STUCK_TASK_SWEEP_INTERVAL_SECONDS=30`, `LIVE_STREAM_TICKET_TTL_SECONDS=30`, `LIVE_STREAM_ALLOWED_ORIGINS=` (empty), `ACTION_APPROVAL_TIMEOUT_SECONDS=300`, `SELF_HEALING_ON_HEAL=allow`. No database migration.

## 0. Upgrading to v1.5.0 (Breaking Changes)

- **Empty `ALLOWLIST_DOMAINS` now blocks everything.** Before the upgrade, set the domains your tasks need (subdomains of a listed domain pass), or `*` to allow all hosts explicitly. After the upgrade, `curl /readyz` must show `checks.allowlist.ready: true`.
- **Re-create vault sessions** that were created under `KMS_PROVIDER=vault` (the old driver used a built-in mock key), under `aws` while AWS was unreachable (same fallback), under a local key that is not exactly 32 bytes (it was padded or truncated), or stored unencrypted. Procedure:
  1. Set `KMS_MASTER_KEY` to exactly 32 bytes (local; with a wrong length every task that uses `use_session` or `save_session_as` fails with `KmsError`, retried and then sent to the DLQ, while other tasks run) or provide working AWS credentials / `VAULT_ADDR` + `VAULT_TOKEN` with a Transit key named `KMS_KEY_ID`.
  2. Check `GET /v1/ops/kms/status` returns `status: "active"` and `/readyz` shows `checks.kms.ready: true`.
  3. In **Session Vault**, press **Refresh**: sessions that no longer decrypt show status `invalid` (`GET /v1/sessions` also returns `invalid_reason`).
  4. **Revoke** each invalid session (admin), then run the login task again with `metadata.save_session_as` (log in by human takeover, never with credentials in a plan).
- **A failed step now fails the task.** Scripts that relied on a run "completing" past a missing selector will now see `failed` with `metadata.error`. Such tasks are not retried and do not reach the DLQ.
- **Steps no longer share one screenshot.** Only a step whose own action produced a screenshot links one; add explicit `screenshot` steps to a plan where evidence is needed.

---

## 1. Stack Initialization

Initialize environment configurations and spin up the containerized architecture:

```bash
cp .env.example .env
docker compose up -d --build
# With the S3 artifact backend (MinIO):
# docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build
```

Execute Alembic database migrations:
```bash
docker compose exec -T api alembic upgrade head
```

Verify service status and readiness:
```bash
docker compose ps
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
```

---

## 2. Accessing the Operations Center

Open your web browser and navigate to:

```text
http://127.0.0.1:8000/operations
```

Verify the following UI components (labels as rendered by `src/browser_agent/templates/operations.html`):
- **Title Bar**: `Browser Agent v1.4 Operations Center (維運中心)` and the `SSO Login with IdP` button.
- **Create Task (建立任務)**: scenario selector (`Normal planner task`, `Fallback planner task`, `SkillHub resolved task`, `SkillHub missing task`, `Redaction metadata task`, `High-risk task`, `Sensitive instruction task`, `Blocked-domain task`), browser engine selector (`Chromium`, `Firefox`, `WebKit (Safari)`), `Enable Zero-Trust DLP Shielding` checkbox, **Create task** and **Fan-out Matrix** buttons. The UI has no caller-plan scenario: submit caller plans through `POST /v1/tasks`.
- **Recent Tasks (近期任務)** with **Approve selected** (grey while disabled, active when a `pending_approval` task is selected).
- **Live Screen & Remote Takeover (雙向遠端接管)**: status pills (`STANDBY` / live, `Live stream not authorised` on a `4401` refusal, `AUTO` / `PAUSED (HITL)`), **Pause & Take Over (HITL)**, **Resume Automation**, **Abort**, the **Action Approval** panel (Kind, Target, Value, URL, Reason, countdown, `Optional note for the decision...`, **Approve Action**, **Deny Action**), the live frame image (click to send a mouse click), the `Type text to send to page...` input and **Send Keys**.
- **Visual Step Replay & Replay Timeline (可視化步驟回放與時間軸)**: step tabs with duration (ms), DOM summary, screenshot (screenshot steps only), `⚡ Healed` badge on healed steps, and the `Full WebM Video Recording (Playwright)` player.
- **Cross-Browser Matrix Execution (跨瀏覽器矩陣執行)**, **Zero-Trust DLP Security (資料防洩中樞)**, **Cluster Federation & HA Topology (同盟拓撲)** with **Re-elect**.
- **Scheduled Tasks (Cron Engine)**: **Create Schedule**, **Evaluate Due**, per-row **Run Now** and **Pause** / **Resume**.
- **Session Vault (Storage State)**: **Refresh**, per-row **Validate** and **Revoke**; status `valid`, `revoked` or `invalid`.
- **Queues & Worker Pools**, **Production Alerting Center** (**Refresh**, **Test Dispatch**), **Observability** with the **Trace Inspector** (`Enter Trace ID...`, **Lookup**), **Reliability / DLQ** (**Refresh DLQ**, **Bulk DLQ replay**, **Recover Stuck Tasks**).
- **Zero-Trust DLP Security** shows `Masked tasks` (`masked_tasks_count`); the top badge reads `DLP: Shielded (<n>)`.

---

## 3. Authentication Verification Smoke Test

Acquire an operator developer token and verify identity:

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/v1/auth/local-token \
  -H "Content-Type: application/json" \
  -d '{"role":"operator"}' | jq -r .access_token)

curl -s -X GET http://127.0.0.1:8000/v1/auth/me \
  -H "Authorization: Bearer $TOKEN"
```

---

## 4. Diagnostics & Production Hardening Audits

### Inspect System Readiness & Alerts
```bash
curl -s -X GET http://127.0.0.1:8000/v1/ops/readiness \
  -H "Authorization: Bearer $TOKEN"

curl -s -X GET http://127.0.0.1:8000/v1/ops/alerts \
  -H "Authorization: Bearer $TOKEN"
```

### Test Outbound Webhook Dispatch (Admin Role)
```bash
ADMIN_TOKEN=$(curl -s -X POST http://127.0.0.1:8000/v1/auth/local-token \
  -H "Content-Type: application/json" \
  -d '{"role":"admin"}' | jq -r .access_token)

curl -s -X POST http://127.0.0.1:8000/v1/ops/alerts/test-dispatch \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"rule_id":"test_alert","severity":"info","message":"Manual verification dispatch"}'
```

### Validate Production-Like Compose Configuration
```bash
docker compose --env-file .env.production.example -f docker-compose.prod.yml config
```

### Validate Kubernetes Manifests & Helm Charts
```bash
# Kustomize validation
kubectl kustomize deploy/k8s/

# Helm Chart linting and templating
helm lint deploy/helm/browser-agent
helm template browser-agent deploy/helm/browser-agent
```

---

## 5. End-to-End Task Lifecycle & Video Replay

1. In `/operations`, go to **`Create Task`**, select `Normal planner task`, and click **`Create task`**.
2. The task enters `pending_approval` (every accepted task does, including low risk). Select the task from the **`Recent Tasks`** list.
3. The **`Approve selected`** button switches to active bright green. Click to approve.
4. The worker consumes the task and runs it through a `GovernedSession`. Status shows `executing`, then `completed` (or `review` when the evaluation does not pass).
5. Under **`Visual Step Replay`**, click individual step tabs to inspect measured duration (ms), DOM summaries, and the screenshot (only on the step that took it). Healed steps display a `⚡ Healed` badge.
6. The **`Full WebM Video Recording`** player loads the full-session WebM video recording for playback.
7. Copy the task's Trace ID and paste it into the **`Trace Inspector`** to explore the hierarchical span tree (one `browser.step:<action>` span per step).

---

## 6. Scheduled Tasks & Session Vault Operations

### Scheduled Tasks
1. Under **`Scheduled Tasks`**, click `Create Schedule`, entering a name and Cron expression (e.g., `0 9 * * *`).
2. Select the schedule and click **`Run Now`** to trigger immediate task dispatch.

### Session Vault
1. Under **`Session Vault`**, click **`Refresh`** to review encrypted `storage_state` credentials. A session that no longer decrypts is listed as `invalid` (`invalid_reason` in `GET /v1/sessions`).
2. Click **`Validate`** to execute a real KMS decryption round-trip (`POST /v1/sessions/{name}/validate`) and verify AAD tenant integrity.
3. Click **`Revoke`** (admin) to mark a compromised or obsolete session as revoked. A later task with `use_session` naming it ends `failed` (`VaultError`).

---

## 7. Operational Drills: HITL, Matrix & Federation

### Bidirectional Remote Takeover (HITL) Drill
1. While a task is executing, click **`Pause & Take Over (HITL)`** (`POST /v1/tasks/{id}/pause`).
2. Verify the takeover pill shows **`PAUSED (HITL)`**; the session pauses at the start of its next step (a running action, including a long `wait`, is not interrupted) and keeps sending one live frame per second.
3. Click on the live frame to inject a click (`POST /v1/tasks/{id}/interact` with `action: click`).
4. Enter text in the `Type text to send to page...` input and click **`Send Keys`** to inject typing (`action: type`).
5. Click **`Resume Automation`** (`POST /v1/tasks/{id}/resume`). Verify `guard.control.resumed` (with `duration_seconds`) and `guard.human.action` appear in the audit timeline.
6. A pause not resumed within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` (default 300) aborts the task.
7. If Pause returns `503 control channel unavailable`, Redis is unreachable: see section 9.

### Cross-Browser Matrix Execution Drill
1. In `Create Task`, click **`Fan-out Matrix`** (`POST /v1/tasks/matrix`).
2. Approve the generated tasks.
3. In the **`Cross-Browser Matrix Execution`** panel, review aggregated execution times, verdicts, self-healing triggers, and rendering differences across Chromium, Firefox, and WebKit.

### Multi-Cluster Federation Failover Drill
1. In the **`Cluster Federation & HA Topology`** panel, observe node heartbeats and the designated Leader node.
2. Click **`Re-elect`** (`POST /v1/ops/federation/re-election`, admin).
3. Verify the leader flag moves to the target node. Federation state lives in the API process memory (`ClusterFederationManager`, lease TTL `FEDERATION_LEASE_TTL_SECONDS`, default 30 s); there is no Redis lease, so each API replica has its own view.

---

## 8. Dead Letter Queue (DLQ) Remediation

- Query DLQ: Inspect failed tasks via `GET /v1/dlq/tasks`. Only infrastructure failures (browser crash, audit store unavailable, unexpected exceptions) after `MAX_TASK_RETRIES` attempts are here; a deterministic step failure is not.
- Replay: Replay an individual task via `POST /v1/dlq/tasks/{id}/replay` or bulk replay via `POST /v1/dlq/tasks/bulk-replay`.
- Quarantine: Isolate poisonous payloads:
  ```bash
  curl -X POST http://127.0.0.1:8000/v1/dlq/tasks/<TASK_ID>/quarantine \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"reason":"Poisonous task payload causing unrecoverable browser panic"}'
  ```

---

## 9. Troubleshooting & Recovery

### Kafka / Zookeeper Stale Sessions
If containers experience `NodeExists` or Zookeeper session timeout issues during rapid restarts:
```bash
docker compose restart zookeeper kafka api worker
```

### Reading a Failed Task (no retry, no DLQ)
A task that ends `failed` without a DLQ entry failed deterministically on its first attempt:
1. `GET /v1/tasks/{id}`: `metadata.error` = `{"type", "message", "step_no"}` (e.g., `TimeoutError` for a selector that does not exist (the Playwright class name of the failed action), `NavigationBlocked`, `PolicyDenied`, `VaultError`, `PlanValidationError`) and `metadata.evaluation` with score 0.
2. **Visual Step Replay**: the failing step is marked failed with its `error_message`; steps after it stay `created`. The `html` artifact holds the page at the failure.
3. **Audit Timeline**: `guard.action.failed` (or `guard.navigation.blocked` / `guard.action.decided` with `verdict: deny`) carries the redacted error and `step_no`.
4. Fix the plan or the page and submit a new task; replaying from the DLQ does not apply.

### Task Stuck in `executing` After a Worker Crash (v1.5.1: automatic recovery)
A worker that dies mid-task (OOM kill, node loss) stops renewing its task lock (`lock:task:{id}`). The **stuck-task reaper** (`services/recovery.py`) recovers such a task:

- **When**: the lock expires `TASK_LOCK_TTL_SECONDS` (300) after the last heartbeat; the task must also be unchanged for `STUCK_TASK_GRACE_SECONDS` (60), which by then it is; the next sweep picks it up within `STUCK_TASK_SWEEP_INTERVAL_SECONDS` (30). Expect recovery **up to `TASK_LOCK_TTL_SECONDS` + the sweep interval** (about 5.5 minutes with the defaults) after the crash.
- **Where**: sweeps run in the worker loop when a Kafka poll returns no message; the lock `reaper:sweep` lets one worker sweep per interval. At least one live worker with idle polls is needed; a fleet that is busy every poll sweeps later.
- **What**: steps of the lost run still `created` / `running` become `failed` (`worker_lost`), `reliability.run_id` is cleared, the task returns to `queued` with `reliability.recovered_count` +1, `last_recovered_at`, `recovery_pending`, the audit gets `task.recovered`, the lock is released and the message republished. The next worker continues the attempt numbers (`reliability.attempt + 1`) and runs the plan again **from step 1**, so plans must be safe to repeat. After `MAX_TASK_RETRIES` recoveries the task goes to `failed` and the DLQ (error type `WorkerLost`); a DLQ replay resets `recovered_count`. An action approval the lost run was waiting for is closed by the recovery: a decision for its `request_id` answers `409` and the panel shows nothing pending until the new run asks again.
- **Stale `queued`**: a task `queued` for `STUCK_QUEUED_SECONDS` (900) with a free lock, or whose publish failed (`reliability.publish_failed`), is republished, at most once per window (`reliability.last_republished_at`).
- **Manual trigger**: **Recover Stuck Tasks** in **Reliability / DLQ** (`POST /v1/ops/tasks/recover-stuck`, operator/admin) runs one sweep for your tenant now and shows `Recovered: <n> requeued, <n> dead-lettered, <n> republished`. It does not shorten the lock TTL: a task whose lock has not expired yet is left alone.
- **Metric**: `browser_agent_tasks_recovered_total{outcome="requeued|dead_lettered|republished"}`.
- **Memory-store limit**: with `RELIABILITY_STORE=memory` locks live in each process, so the reaper cannot see a worker's lock from another process and may take a running task. Use `RELIABILITY_STORE=redis` whenever API and worker run in separate processes (Compose, Kubernetes).

### `task.stale_run_discarded` in the Audit Timeline
A run found that it no longer owns the task and dropped its writes. `payload.reason`:
- `lock_lost`: its heartbeat found the task lock no longer its own (it expired during a Redis outage or a long stall, or another owner holds it), so the session was aborted at its next control check;
- `superseded`: the task's `reliability.run_id` changed (the reaper recovered it, a newer run started).

This is expected after a worker stall or a recovery; the newer run owns the task. **In-flight caveat**: the browser action that was running when the lock was lost may still have completed on the target site (database state and later actions are protected). Check the target system before replaying a non-idempotent plan.

### Action Waiting for Approval
A step flagged `require_approval` (or a healed target with `SELF_HEALING_ON_HEAL=require_approval`) holds the task in `executing` with the task lock until an approver decides in the **Action Approval** panel, the wait reaches `ACTION_APPROVAL_TIMEOUT_SECONDS` (task `failed`, `ApprovalTimeout`), or an operator presses **Abort** (task `aborted`). A Pause sent meanwhile applies after the decision. `409` on a decision means the request is no longer pending (already decided, timed out, or a newer request).

### Live View Shows `Live stream not authorised`
The socket was closed with `4401`. Read the latest `task.live_stream_denied` audit entry: `reason: origin` means the browser origin does not match the API's `Host` (set `LIVE_STREAM_ALLOWED_ORIGINS`, section 0a); `ticket_invalid` usually means a ticket older than `LIVE_STREAM_TICKET_TTL_SECONDS` or reused (re-select the task to fetch a new one).

### Approve or Replay Returns `503 task queue unavailable`
Since v1.5.0, approve and DLQ replay commit the `queued` status first and publish the Kafka message second (before that, a worker could read the message before the commit, skip the task and leave it stuck in `queued`). If publishing fails, the task returns to its previous status (`pending_approval`, or `failed` for a replay) with a `task.queue_publish_failed` audit entry. Remedy: restore Kafka (`docker compose restart zookeeper kafka api worker` for stale sessions), then approve or replay again.

### Redis Down: Control Routes Return `503`
With `RELIABILITY_STORE=redis`, Pause, Resume, Interact, Abort, live-frame, the live-stream ticket route and the action-approval routes return `503 control channel unavailable` and the live-stream WebSocket closes with code `1011` while Redis is unreachable. If a running task's lock expires during the outage, the heartbeat's next renewal reports it lost and the run ends with `task.stale_run_discarded` (`lock_lost`). A running task's control check also fails (`ControlUnavailable`); that is an infrastructure error, so the attempt is retried up to `MAX_TASK_RETRIES` and then sent to the DLQ (replay it after Redis is back). Restore Redis (`docker compose restart redis`), then retry the command. Commands queued in `ba:control:{task_id}` expire after one hour.

### KMS Unavailable
`GET /v1/ops/kms/status` shows `status: "unavailable"` with `error`. Tasks with `save_session_as` / `use_session` fail with `VaultError` until it is fixed; there is no fallback key.

### Full Automated Verification Suite
```bash
pytest -q
python -m compileall src tests worker alembic
git diff --check
docker compose exec -T api pytest -q
```
