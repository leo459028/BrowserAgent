# Operations Center Manual Testing Guide (v1.5.1)

This manual testing guide provides end-to-end operational instructions for verifying the **BrowserAgent Operations Center** on v1.5.1: the worker runs every task through the `browser_guard` governed session core (v1.5.0), and v1.5.1 adds stuck-task recovery, run fencing, ticket-authenticated live streaming, action-level approval and the `select` / `wait_for` plan actions.

---

## Environment Initialization

Start Docker Desktop first, then bring the stack up (API and worker run in **separate containers**; pause, takeover, abort and live view cross them through Redis):

```powershell
Copy-Item .env.example .env   # first time only; ALLOWLIST_DOMAINS must not be empty
docker compose up -d --build
# Optional, to verify the S3 artifact backend (MinIO):
# docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build
```

Execute database schema migrations and check readiness:
```powershell
docker compose exec -T api alembic upgrade head
Invoke-RestMethod http://127.0.0.1:8000/readyz | ConvertTo-Json -Depth 4
```

Expected: `status` `ready`, `checks.allowlist.ready` `true` (`domains_count` 2 with the default `example.com,example.org`, 3 after adding `api` for the v1.5.1 walkthrough), `checks.kms.ready` `true`.

If Kafka or ZooKeeper sessions are stale after a restart:
```powershell
docker compose restart zookeeper kafka api worker
```

Open your browser and navigate to the Operations Center:
```text
http://127.0.0.1:8000/operations
```
> **Note**: navigating to `http://localhost:8000/operation` or the root path `http://localhost:8000/` redirects (307) to `/operations`.

The UI has no caller-plan scenario: tasks with a caller-supplied plan are created with PowerShell (below) and then approved, watched and replayed in the UI. Define this helper once per PowerShell session:

```powershell
$base = "http://127.0.0.1:8000"
function Get-RoleHeaders($role) {
    $t = Invoke-RestMethod -Method Post -Uri "$base/v1/auth/local-token" -ContentType "application/json" -Body (@{role=$role} | ConvertTo-Json)
    @{ Authorization = "Bearer $($t.access_token)" }
}
function New-PlanTask($title, $plan, $extra = @{}, $domains = @("example.com")) {
    $metadata = @{ domains = $domains; plan = $plan } + $extra
    $body = @{ title = $title; instructions = "Manual test: $title"; risk_level = "low"; metadata = $metadata } | ConvertTo-Json -Depth 8
    Invoke-RestMethod -Method Post -Uri "$base/v1/tasks" -Headers (Get-RoleHeaders "creator") -ContentType "application/json" -Body $body
}
```

---

## Core Library Verification (no Docker)

The `browser_guard` core library needs no containers. From the repository root:

```powershell
pip install -r requirements.txt
playwright install chromium firefox webkit
python examples/governed_session_demo.py
```

The command must exit with code `0` and print:
- an approval line for `click #submit` ending in `-> approved`;
- the observation snapshot, in which the support token appears as `Bearer [REDACTED_TOKEN]` and the button reads `Order placed`;
- `screenshot:` followed by a PNG path under `scratch/browser_guard_demo/artifacts/`;
- the numbered event list, starting with `session.started`, ending with `session.ended`, and containing `navigation.blocked` (the outbound link to `127.0.0.1`) and `approval.requested` / `approval.resolved`.

Then confirm the secret never reached the log (expected output: `False`):

```powershell
Select-String -Path scratch/browser_guard_demo/events.jsonl -Pattern "demo-password" -Quiet
```

Optionally run the demo on another engine (`--engine firefox`, `--engine webkit`) and the core tests (`pytest tests/core -q`).

---

## Navigation Bar & Health Badges Overview

Upon loading the page, the top navigation bar displays:
- **Title**: `Browser Agent v1.4 Operations Center (維運中心)` (the template title is unchanged in v1.5.x).
- **System Alert Badge** (`#system-alert-badge`): `All Systems Normal` or an alerting state from `GET /v1/ops/alerts`.
- **Vault KMS Badge** (`#vault-kms-badge`): `Vault: KMS (AES-256-GCM)`. This badge is static; the real KMS state is `GET /v1/ops/kms/status` (`active` / `unavailable`) and `/readyz` `checks.kms`.
- **DLP Badge** (`#dlp-shield-badge`): `DLP: Shielded (n)`, where `n` is `masked_tasks_count` from `GET /v1/ops/dlp/status` (v1.5.1: tasks of your tenant that ran with the DLP mask); the same number appears as `Masked tasks` in **Zero-Trust DLP Security**.
- **Federation Badge** (`#cluster-fed-badge`): `Federation: Leader (healthy/total)` or `Follower`.
- **OIDC Badge** (`#oidc-sso-badge`): `OIDC: Ready`, and the **SSO Login with IdP** button.
- **OTLP Badge** (`#otlp-stream-badge`): `OTLP: Ready` or `OTLP: Streaming (n)`.
- **Platform Badge** (`#k8s-platform-badge`): `Platform: Docker / Standalone` under Compose, `Platform: Kubernetes (K8s)` in a cluster.
- **Identity / RBAC**: the `#active-role` selector switches between `creator`, `approver`, `operator` and `admin`; **Try operator create** shows a `403`.

---

## v1.5.1 Walkthrough (Hardening)

These steps cover what v1.5.1 adds. Steps H4 and H5 drive the worker's browser against the API's own `/operations` page (it has a `<select>` and text inputs; example.com has neither), reached inside Compose as `http://api:8000`. Add `api` to the allowlist for them and restart:

```powershell
# in .env (docker-compose.yml reads it): ALLOWLIST_DOMAINS=example.com,example.org,api
docker compose up -d api worker
$opsPage = "http://api:8000/operations"
```

### Step H1: Recover a task whose worker died
1. Create a long task and approve it in the UI (**Approve selected**):
   ```powershell
   $long = @(@{action="goto"; url="https://example.com"}) + (1..10 | ForEach-Object { @{action="wait"; ms=3000} })
   $h1 = New-PlanTask "Worker crash recovery" $long
   ```
2. When it is `executing` (step 2 or later), kill the worker and start it again:
   ```powershell
   docker compose kill worker
   docker compose up -d worker
   ```
3. Select the task: it stays `executing` while its task lock is still valid. In **Reliability / DLQ** press **Recover Stuck Tasks**: the status line shows `Recovered: 0 requeued, 0 dead-lettered, 0 republished` (the lock has not expired yet, so the task is left alone).
4. Wait. Within `TASK_LOCK_TTL_SECONDS` + `STUCK_TASK_SWEEP_INTERVAL_SECONDS` (300 + 30 s with the defaults) the restarted worker's sweep returns the task to `queued`, then runs it again from step 1. Pressing **Recover Stuck Tasks** after the lock expired does the same at once and shows `Recovered: 1 requeued, ...`.
   To shorten the wait, put `TASK_LOCK_TTL_SECONDS=30` in `.env` (docker-compose.yml reads it) and run `docker compose up -d api worker` before step 1.
5. Expected: the task ends `completed`; `metadata.reliability` shows `attempt` 2, `recovered_count` 1 and `last_recovered_at`, and no longer `recovery_pending`; the steps of the lost run are `failed` with `worker_lost` in the timeline; **Audit Timeline** shows `task.recovered` (`recovered_count` 1, `lost_run_id`, `steps_failed`).
6. `Invoke-WebRequest "$base/metrics" -Headers (Get-RoleHeaders "operator") | Select-String browser_agent_tasks_recovered_total` shows the counter (in the API process only when the manual button did the recovery; the worker's own sweeps count in the worker process).

### Step H2: Unauthorised live-stream socket
1. Start a long task as in Step H1 (new task, approve) and select it while `executing`: the live pill shows `● LIVE STREAMING` and frames arrive (the page fetched a ticket first: `POST /v1/tasks/{id}/live-stream/ticket` in the network tab, then the socket URL with `?ticket=`; the ticket appears nowhere in `docker compose logs api`, which shows `ticket=[REDACTED]`).
2. In the browser console, open the socket without a ticket (replace the id):
   ```js
   const ws = new WebSocket(`ws://${location.host}/v1/tasks/<task-id>/live-stream`);
   ws.onclose = (e) => console.log("closed", e.code);
   ```
3. Expected: `closed 4401`, and the page's own live view keeps streaming. **Audit Timeline** of the task shows `task.live_stream_denied` with `reason` `ticket_missing`.
4. Repeat with `?ticket=abc`: `closed 4401`, reason `ticket_invalid`.

### Step H3: Approve Action, Deny Action, Abort during the wait
1. Create and approve a task whose step 3 needs approval and carries a secret value:
   ```powershell
   $approvalPlan = @(
       @{action="goto"; url=$opsPage},
       @{action="wait_for"; target="#action-approval-note"; timeout_ms=10000},
       @{action="fill"; target="#action-approval-note"; value="approval-code-1234"; secret=$true; require_approval=$true},
       @{action="screenshot"}
   )
   $h3 = New-PlanTask "Action approval" $approvalPlan @{} @("api")
   ```
2. Select the task while `executing`. When step 3 is reached the **Action Approval** panel shows `Step 3 is waiting for approval.`, Kind `fill`, Target `#action-approval-note`, Value `[SECRET]` (never the code), URL `http://api:8000/operations`, Reason `plan step requires approval`, a countdown, and **Approve Action** / **Deny Action** turn active.
3. Type `checked` in `Optional note for the decision...` and press **Approve Action**. Expected: the panel returns to `No action is waiting for approval.`; the task completes; **Visual Step Replay** step 3 shows `Approval: approved by approver@example.com — checked`; the audit shows `task.action_approved` (with `request_id` and the note) and `guard.approval.resolved`; no audit row or step output contains `approval-code-1234`.
4. Run the same plan again and press **Deny Action**: the task ends `failed` with `metadata.error.type` `ApprovalDenied`, step 3 `failed` with `Approval: denied by ...`, audit `task.action_denied`, no DLQ entry.
5. Run it a third time and press **Abort** while the panel waits: the task ends `aborted` at once (no need to wait for the approval timeout).
6. Optional: with `GET /v1/tasks/<id>/action-approval` as `operator` the record is readable, but `POST` as `operator` returns `403`; a second `POST` for the same `request_id` returns `409` and the panel says `This action is no longer waiting.`

### Step H4: `select` + `wait_for` plan with a role target on three engines
```powershell
$matrixPlan = @(
    @{action="goto"; url=$opsPage},
    @{action="wait_for"; target='role=button[name="Create task"]'; timeout_ms=10000},
    @{action="select"; target="#browser-engine-select"; value="firefox"},
    @{action="screenshot"}
)
$body = @{ title = "Select and wait_for"; instructions = "v1.5.1 plan actions"; engines = @("chromium","firefox","webkit"); risk_level = "low"; metadata = @{ domains = @("api"); plan = $matrixPlan } } | ConvertTo-Json -Depth 8
$m = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/matrix" -Headers (Get-RoleHeaders "creator") -ContentType "application/json" -Body $body
```
Approve the three tasks in the UI. Expected: all three end `completed`; in **Cross-Browser Matrix Execution** (**Refresh**) Chromium, Firefox and WebKit are listed; each replay shows four steps with the screenshot on step 4. A plan with `@{action="wait_for"; target="#x"; timeout_ms=0}` or `@{action="select"; target="#x"}` is rejected with `422` (`timeout_ms must be a positive integer`, `select requires value`).

### Step H5: Pause during the last step
1. Create and approve a task whose last step is long:
   ```powershell
   $h5 = New-PlanTask "Last-step pause" @(@{action="goto"; url="https://example.com"}, @{action="wait"; ms=15000})
   ```
2. While step 2 runs, press **Pause & Take Over (HITL)**. Expected: when the wait ends the takeover pill shows `PAUSED (HITL)` and frames arrive every second (before v1.5.1 the run ended and the pause was lost). Press **Resume Automation**: the task ends `completed` with `human_intervened` true.
3. Repeat and press **Abort** during the last step: the task ends `aborted`.

### Step H6: DLP badge and masked tasks
**Zero-Trust DLP Security** shows `Masked tasks` with a number, and the top badge reads `DLP: Shielded (<same number>)`. `GET /v1/ops/dlp/status` returns `masked_tasks_count` and no longer `masked_elements_count` or `redacted_strings_count`.

---

## Regression Walkthrough (v1.5.0 features)

### Step 1: `/operations` loads cleanly
1. Open `http://127.0.0.1:8000/operations` with the browser developer tools open.
2. Expected: no console errors and no failed network requests; **Runtime** shows Health and Ready as passing.

### Step 2: Five-step caller plan, approval button
1. Create the task:
   ```powershell
   $plan = @(
       @{action="goto"; url="https://example.com"},
       @{action="wait"; ms=8000},
       @{action="extract_text"; target='p[lang="en"]'},
       @{action="screenshot"},
       @{action="wait"; ms=8000}
   )
   $t1 = New-PlanTask "Five-step caller plan" $plan
   $t1.status   # pending_approval
   ```
2. In **Recent Tasks (近期任務)** press **Refresh**; the task shows `pending_approval`.
3. With no task selected **Approve selected** is grey (disabled). Click the task: **Approve selected** turns bright green. **Task Detail** shows `metadata.planner.source` `caller` in the task JSON.
4. Click **Approve selected**.

### Step 3: Live view, pause, takeover, resume
1. Keep the task selected. Status moves `queued` → `executing`; the **Live Screen & Remote Takeover (雙向遠端接管)** card shows frames of example.com (`Step:`, `URL:` and `Engine:` update).
2. While step 2 (the first `wait`) runs, press **Pause & Take Over (HITL)**. The takeover pill shows `PAUSED (HITL)`. The pause takes effect at the start of the next step (a running `wait` finishes first); from then on a frame arrives every second.
3. Click anywhere on the live frame (a click is sent with `POST /v1/tasks/{id}/interact`, `action: click`).
4. Type `hello` in the `Type text to send to page...` input and press **Send Keys** (`action: type`).
5. Press **Resume Automation**. The pill returns to `AUTO`; the task finishes the remaining steps and ends `completed`.
6. **Audit Timeline**: `guard.control.paused`, `guard.human.action` (twice; the typed text recorded as `[SECRET]`), `guard.control.resumed` with `duration_seconds`, then `task.human_intervened`.

### Step 4: Abort a long task
1. Create and approve a task made of short waits (approve it in the UI as in Step 2):
   ```powershell
   $waits = @(@{action="goto"; url="https://example.com"}) + (1..10 | ForEach-Object { @{action="wait"; ms=3000} })
   $t2 = New-PlanTask "Long wait to abort" $waits
   ```
2. When it is `executing`, select it and press **Abort**.
3. Expected: the live pill shows `ABORTED`, the task status becomes `aborted` within one wait step (about 3 s), `metadata.abort_reason` is set, and the remaining steps stay `created`.

### Step 5: Visual Step Replay of the first task
1. Select the Step 2 task and open **Visual Step Replay & Replay Timeline (可視化步驟回放與時間軸)**.
2. Expected: five step tabs; durations differ per step (the waits about 8000 ms, the others much shorter); the screenshot appears **only on step 4** (`screenshot`); step 3 shows the extracted English paragraph (example.com has no `h1` and several `p`, so the plan targets `p[lang="en"]`) in its output; the `Full WebM Video Recording (Playwright)` player plays the run.
3. Copy the trace id shown as `Trace: ...`, paste it into **Trace Inspector** (`Enter Trace ID...`) and press **Lookup**: one `browser.step:<action>` span per step.

### Step 6: Failed step, no retry, no DLQ
1. Create and approve a task that clicks a selector that does not exist:
   ```powershell
   $bad = @(@{action="goto"; url="https://example.com"}, @{action="click"; target="#does-not-exist"}, @{action="screenshot"})
   $t3 = New-PlanTask "Missing selector" $bad
   ```
2. With self-healing on (`SELF_HEALING_ENABLED=true`, the default) the target is probed for 3 s, the resolver finds no replacement, and the task ends `failed` within a few seconds. Step 2 is `failed` with its error, step 3 stays `created`; `metadata.error` = `{type: "TimeoutError", message: "TimeoutError: Locator.wait_for: Timeout 3000ms exceeded. ...", step_no: 2}` (`type` is the class name of the underlying error). With self-healing off the click waits the full action timeout (`TASK_TIMEOUT_SECONDS`).
3. `Invoke-RestMethod "$base/v1/dlq/tasks" -Headers (Get-RoleHeaders "operator")` does **not** list it.
4. `docker compose logs worker | Select-String $t3.task_id` shows one attempt only.

### Step 7: Invalid plan returns 422
```powershell
try {
    New-PlanTask "Invalid plan" @(@{action="goto"}) | Out-Null
} catch {
    $_.Exception.Response.StatusCode.value__     # 422
    $_.ErrorDetails.Message                      # {"detail":{"message":"invalid plan","errors":[{"step_no":1,"action":"goto","message":"goto requires url"}]}}
}
```
No task is created.

### Step 8: Session Vault save, reuse, revoke
1. Save a session (approve in the UI and wait for `completed`):
   ```powershell
   $s1 = New-PlanTask "Save session" @(@{action="goto"; url="https://example.com"}) @{save_session_as="manual-demo"}
   ```
2. **Session Vault (Storage State)** → **Refresh**: `manual-demo` is listed with status `valid`; **Validate** returns valid.
3. Reuse it (approve; expected `completed`):
   ```powershell
   $s2 = New-PlanTask "Use session" @(@{action="goto"; url="https://example.com"}) @{use_session="manual-demo"}
   ```
4. Press **Revoke** on `manual-demo` (sent as `admin`); status becomes `revoked`.
5. Run a third task with `use_session="manual-demo"` and approve it: it ends `failed` with `metadata.error.type` `VaultError` and no browser step runs.

### Step 9: Regression pass
- **Scheduled Tasks (Cron Engine)**: **Create Schedule** (e.g., `*/5 * * * *` with the default template), **Run Now** creates a task, **Pause** / **Resume** toggles `is_active` (sent as `operator`, which may change only `is_active`), **Evaluate Due** runs.
- **Production Alerting Center**: **Refresh**, **Test Dispatch** reports the dispatch result.
- **Trace Inspector**: as in Step 5.
- **Reliability / DLQ**: **Refresh DLQ**; replay and quarantine work for an infrastructure-failed task (if any).
- **Metrics**: the card loads (`GET /metrics`).
- **Planner / SkillHub**: **Register built-in skills**, then the `SkillHub resolved task` and `SkillHub missing task` scenarios.
- **Cross-Browser Matrix Execution**: in **Create Task** press **Fan-out Matrix**; approve the three tasks; the matrix table (**Refresh**) shows Chromium, Firefox and WebKit results.
- Existing scenarios: `Normal planner task`, `Fallback planner task`, `SkillHub resolved task`, `SkillHub missing task` run as before; `Blocked-domain task` ends `blocked` (`domain not allowlisted`).

### Step 10: Smoke script
Run the PowerShell script at the end of this guide; it must print `v1.5.1 Verification Completed Successfully!`.

---

## Frequently Asked Questions (FAQ)

### Q1: Why is the `Approve selected` button greyed out and unclickable?
**Answer: This is a built-in safety guardrail.**
- `Approve selected` is only active when a task in `pending_approval` is selected. Every accepted task starts there, low-risk ones included.
- If no task is selected, or the selected task is already `queued`, `executing`, `completed`, `failed`, `blocked` or `aborted`, the button stays disabled to prevent duplicate approvals.

### Q2: Why does a step have no screenshot?
**Answer:** since v1.5.0 each step links only the screenshot **its own action** produced. Only `screenshot` steps take one; `goto`, `click`, `wait` and the others show none. Add a `screenshot` step to the plan wherever you need evidence.

### Q3: Why is a task with a failed step not in the DLQ?
**Answer:** a deterministic failure (selector not found, navigation outside the allowlist, policy denial, invalid caller plan, missing or revoked vault session) would fail the same way again, so the task ends `failed` immediately: no retry, no DLQ entry. Read `metadata.error` (`type`, `message`, `step_no`) and the failed step's error. Only infrastructure errors (browser crash, audit store unavailable, Redis control errors, unexpected exceptions) are retried up to `MAX_TASK_RETRIES` and then sent to the DLQ.

### Q4: What does `503` on Pause mean?
**Answer:** `503 control channel unavailable`: the API could not reach Redis (`ba:control:{task_id}`), so the command was not delivered. The same applies to Resume, Send Keys / canvas clicks, Abort and the live frame. Check `docker compose ps redis`, restart Redis, and press the button again.

### Q5: I pressed Pause but the task kept going for a few seconds. Why?
**Answer:** control commands are applied at the start of the next step; an action already running (for example a long `wait`) finishes first. Use several short waits where an operator may need to step in.

### Q6: When are the takeover controls enabled?
- **Pause & Take Over (HITL)** and **Abort** are enabled when the selected task is `executing`.
- After pausing, the live frame accepts clicks, and the text input with **Send Keys** and **Resume Automation** are enabled. A pause not resumed within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` (300 s) aborts the task.

### Q7: Why is the video player empty?
**Answer:** the video is written when the session ends; a task with `record_video` false or one still executing has no video yet. Select the task again after it finishes.

### Q8: Does the DLP blur affect automation?
**Answer: No.** The blur is a CSS mask on pixels (screenshots, video, live frames); the DOM and locators are unchanged.

### Q9: What happens if the federation leader node fails?
**Answer:** node state lives in the API process memory (`ClusterFederationManager`). When the leader's last heartbeat is older than `FEDERATION_LEASE_TTL_SECONDS` (default 30 s), the next election check promotes a healthy standby. There is no Redis lease.

### Q10: A session I saved before upgrading shows `invalid`. Why?
**Answer:** v1.5.0 KMS providers fail closed. Sessions written under the old Vault/AWS fallback keys, a local key that was not exactly 32 bytes, or unencrypted no longer decrypt. Revoke them and create them again (`RUNBOOK.md`, section 0).


### Q11: The live view shows `Live stream not authorised`. Why?
**Answer:** the socket was refused with close code `4401` (v1.5.1). Every open needs a fresh single-use ticket, which the page fetches when you select an executing task; select the task again. If it happens every time, read the task's `task.live_stream_denied` audit entry: `reason: origin` means the browser's origin does not match the `Host` the API receives (a proxy rewriting `Host`): set `LIVE_STREAM_ALLOWED_ORIGINS`. A refusal does not fall back to frame polling.

### Q12: Why are **Approve Action** and **Deny Action** grey?
**Answer:** they are active only while the selected task's session is waiting for an action approval (a step with `require_approval`, or a healed target with `SELF_HEALING_ON_HEAL=require_approval`). Decisions are sent as `approver`; an `operator` may view the pending action but not decide. `This action is no longer waiting.` means the request was already decided, timed out, or replaced (`409`), for example after the reaper recovered the task. `Approval state unavailable: <error>` means the lookup itself failed (for example `503` when Redis is down): an action may still be waiting, so refresh once the API answers.

### Q13: A task stays `executing` after its worker crashed. When is it recovered?
**Answer:** once its task lock expires (`TASK_LOCK_TTL_SECONDS`, 300 s) the next reaper sweep (every `STUCK_TASK_SWEEP_INTERVAL_SECONDS`, 30 s, on an idle worker) returns it to `queued`; **Recover Stuck Tasks** runs a sweep at once but does not shorten the lock. The task then runs again from step 1.

---

## Minimum Acceptance Checklist

- [ ] `/readyz` returns `ready` with `checks.allowlist.ready` and `checks.kms.ready` true.
- [ ] (v1.5.1) A task whose worker was killed returns to `queued` after its lock expires and completes with `attempt` 2; `task.recovered` is audited; **Recover Stuck Tasks** reports its counts.
- [ ] (v1.5.1) A live-stream socket without a ticket closes with `4401` and is audited as `task.live_stream_denied`, while the page's own live view streams.
- [ ] (v1.5.1) A `require_approval` step shows the real target and `[SECRET]` in **Action Approval**; **Approve Action** continues, **Deny Action** ends the task `failed` (`ApprovalDenied`), **Abort** during the wait ends it `aborted`; Step Replay shows the `Approval:` line.
- [ ] (v1.5.1) A `select` + `wait_for` plan with a `role=` target completes on Chromium, Firefox and WebKit.
- [ ] (v1.5.1) A pause sent during the last step is applied.
- [ ] (v1.5.1) `Masked tasks` and the `DLP: Shielded (n)` badge show `masked_tasks_count`.
- [ ] `/operations` loads with no console or network errors.
- [ ] A five-step caller-plan task enters `pending_approval`; **Approve selected** turns from grey to green when selected; after approval it runs (`executing`) and completes.
- [ ] Live frames arrive; **Pause & Take Over (HITL)**, a canvas click, **Send Keys** and **Resume Automation** work with API and worker in separate containers; the audit shows `guard.control.paused`, `guard.human.action`, `guard.control.resumed`.
- [ ] **Abort** ends a long task `aborted`.
- [ ] Visual Step Replay shows differing per-step durations, a screenshot only on the screenshot step, and the video plays.
- [ ] A task clicking a missing selector ends `failed`, is not listed by `GET /v1/dlq/tasks`, and ran one attempt.
- [ ] `POST /v1/tasks` with an invalid plan returns `422` with the error list.
- [ ] Session save / reuse works; after **Revoke**, a task using the session ends `failed`.
- [ ] Scheduled Tasks (**Run Now**, **Pause** / **Resume**), Alerts (**Test Dispatch**), Trace Inspector, DLQ, metrics, SkillHub and **Fan-out Matrix** on three engines still work.
- [ ] RBAC: **Try operator create** is refused; a `trace` artifact download as `creator` returns `403`.
- [ ] `python examples/governed_session_demo.py` exits `0`, shows `navigation.blocked` and `approval.resolved`, and `events.jsonl` does not contain `demo-password`.
- [ ] The smoke script prints its success line.

---

## PowerShell Automated Smoke Verification Script

Execute the following PowerShell script (Windows PowerShell 5.1 or later) against the running Compose stack to verify the core v1.5.1 endpoints (it needs only the default allowlist):

```powershell
$ErrorActionPreference = "Stop"
$base = "http://127.0.0.1:8000"

# 1. Acquire tokens across all roles
function Get-Token($role) {
    (Invoke-RestMethod -Method Post -Uri "$base/v1/auth/local-token" -ContentType "application/json" -Body (@{role=$role} | ConvertTo-Json)).access_token
}
$opHeaders = @{ Authorization = "Bearer $(Get-Token 'operator')" }
$creatorHeaders = @{ Authorization = "Bearer $(Get-Token 'creator')" }
$approverHeaders = @{ Authorization = "Bearer $(Get-Token 'approver')" }

# 2. Readiness: allowlist and KMS configuration checks
$ready = Invoke-RestMethod -Method Get -Uri "$base/readyz"
if (-not $ready.checks.allowlist.ready) { throw "ALLOWLIST_DOMAINS is empty: $($ready.warnings -join '; ')" }
Write-Host "Readiness: $($ready.status), allowlist domains: $($ready.checks.allowlist.domains_count), KMS ready: $($ready.checks.kms.ready)" -ForegroundColor Cyan

$kms = Invoke-RestMethod -Method Get -Uri "$base/v1/ops/kms/status" -Headers $opHeaders
Write-Host "KMS: provider $($kms.provider), status $($kms.status)" -ForegroundColor Cyan

# 3. DLP status and federation topology
$dlpStatus = Invoke-RestMethod -Method Get -Uri "$base/v1/ops/dlp/status" -Headers $opHeaders
$dlpKeys = $dlpStatus.PSObject.Properties.Name
if (-not ($dlpKeys -contains "masked_tasks_count") -or ($dlpKeys -contains "masked_elements_count")) { throw "DLP status does not have the v1.5.1 shape" }
Write-Host "DLP Status: $($dlpStatus.status), Active Rules: $($dlpStatus.active_rules.Count), Masked tasks: $($dlpStatus.masked_tasks_count)" -ForegroundColor Cyan
$fedNodes = Invoke-RestMethod -Method Get -Uri "$base/v1/ops/federation/nodes" -Headers $opHeaders
Write-Host "Cluster Status: $($fedNodes.cluster_status), Leader Node: $($fedNodes.leader_node_id)" -ForegroundColor Cyan

# 4. An invalid caller plan must be rejected with 422
$invalidBody = @{ title = "Invalid plan"; instructions = "smoke"; risk_level = "low"; metadata = @{ domains = @("example.com"); plan = @(@{ action = "goto" }) } } | ConvertTo-Json -Depth 8
$status = $null
try {
    Invoke-RestMethod -Method Post -Uri "$base/v1/tasks" -Headers $creatorHeaders -ContentType "application/json" -Body $invalidBody | Out-Null
} catch {
    $status = $_.Exception.Response.StatusCode.value__
}
if ($status -ne 422) { throw "expected 422 for an invalid plan, got $status" }
Write-Host "Invalid plan rejected: HTTP $status" -ForegroundColor Green

# 5. A caller-plan task: create, approve, wait for the worker
$planBody = @{
    title = "Smoke caller plan"
    instructions = "Open example.com, read the heading, take a screenshot"
    risk_level = "low"
    metadata = @{
        domains = @("example.com")
        plan = @(
            @{ action = "goto"; url = "https://example.com" },
            @{ action = "extract_text"; target = 'p[lang="en"]' },
            @{ action = "screenshot" }
        )
    }
} | ConvertTo-Json -Depth 8
$task = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks" -Headers $creatorHeaders -ContentType "application/json" -Body $planBody
if ($task.status -ne "pending_approval") { throw "expected pending_approval, got $($task.status)" }
Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/$($task.task_id)/approve" -Headers $approverHeaders -ContentType "application/json" -Body '{"note":"smoke"}' | Out-Null
$detail = $null
foreach ($i in 1..60) {
    Start-Sleep -Seconds 2
    $detail = Invoke-RestMethod -Method Get -Uri "$base/v1/tasks/$($task.task_id)" -Headers $opHeaders
    if ($detail.status -in @("completed", "review", "failed", "aborted")) { break }
}
if ($detail.status -ne "completed") { throw "caller-plan task ended $($detail.status): $($detail.metadata.error | ConvertTo-Json -Compress)" }
if ($detail.metadata.planner.source -ne "caller") { throw "planner source is $($detail.metadata.planner.source)" }
$replay = Invoke-RestMethod -Method Get -Uri "$base/v1/tasks/$($task.task_id)/replay" -Headers $opHeaders
$shots = @($replay.steps_visual | Where-Object { $_.screenshot_artifact_id })
if ($replay.steps_visual.Count -ne 3 -or $shots.Count -ne 1 -or $shots[0].step_no -ne 3) { throw "unexpected replay steps" }
Write-Host "Caller-plan task completed: 3 steps, screenshot on step 3 only" -ForegroundColor Green

# 6. HITL control routes reach the control channel (a task that is not executing simply has the commands queued)
$pauseRes = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/$($task.task_id)/pause" -Headers $opHeaders -ContentType "application/json" -Body '{"reason":"Manual Inspection"}'
$resumeRes = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/$($task.task_id)/resume" -Headers $opHeaders
Write-Host "Control channel: paused=$($pauseRes.paused) resumed=$($resumeRes.resumed)" -ForegroundColor Yellow

# 6b. v1.5.1 live-stream tickets: a socket without a ticket is closed with 4401, one with a ticket stays open
$wsBase = "ws://127.0.0.1:8000/v1/tasks/$($task.task_id)/live-stream"
function Get-WsCloseCode($uri, $waitMs) {
    $ws = New-Object System.Net.WebSockets.ClientWebSocket
    $ws.ConnectAsync([Uri]$uri, [Threading.CancellationToken]::None).GetAwaiter().GetResult()
    $buffer = New-Object System.ArraySegment[byte] -ArgumentList (, (New-Object byte[] 4096))
    $cts = New-Object System.Threading.CancellationTokenSource $waitMs
    try {
        $ws.ReceiveAsync($buffer, $cts.Token).GetAwaiter().GetResult() | Out-Null
        return [int]$ws.CloseStatus
    } catch {
        return 0   # nothing received before the timeout: the socket stayed open
    } finally {
        $ws.Dispose()
    }
}
$refused = Get-WsCloseCode $wsBase 5000
if ($refused -ne 4401) { throw "expected close code 4401 without a ticket, got $refused" }
$ticket = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/$($task.task_id)/live-stream/ticket" -Headers $opHeaders
if ($ticket.expires_in -ne 30) { throw "unexpected ticket lifetime $($ticket.expires_in)" }
$accepted = Get-WsCloseCode "$($wsBase)?ticket=$([Uri]::EscapeDataString($ticket.ticket))" 2000
if ($accepted -ne 0) { throw "socket with a valid ticket was closed with $accepted" }
$reused = Get-WsCloseCode "$($wsBase)?ticket=$([Uri]::EscapeDataString($ticket.ticket))" 5000
if ($reused -ne 4401) { throw "a reused ticket was not refused (got $reused)" }
Write-Host "Live stream: no ticket -> 4401, valid ticket -> open, reused ticket -> 4401" -ForegroundColor Green

# 6c. v1.5.1 action approval and stuck-task recovery routes
$approval = Invoke-RestMethod -Method Get -Uri "$base/v1/tasks/$($task.task_id)/action-approval" -Headers $approverHeaders
if ($approval.pending -ne $false) { throw "a completed task has a pending action approval" }
$status = $null
try {
    Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/$($task.task_id)/action-approval/not-pending" -Headers $approverHeaders -ContentType "application/json" -Body '{"approved":true,"reason":"smoke"}' | Out-Null
} catch {
    $status = $_.Exception.Response.StatusCode.value__
}
if ($status -ne 409) { throw "expected 409 for a decision without a pending approval, got $status" }
$recovery = Invoke-RestMethod -Method Post -Uri "$base/v1/ops/tasks/recover-stuck" -Headers $opHeaders
Write-Host "Action approval: pending=$($approval.pending), stale decision -> 409; Recover stuck: scanned $($recovery.scanned), requeued $(@($recovery.requeued).Count), dead-lettered $(@($recovery.dead_lettered).Count), republished $(@($recovery.republished).Count)" -ForegroundColor Green

# 7. Cross-browser matrix dispatch (Chromium, Firefox, WebKit)
$matrixBody = @{
    title = "E2E Cross-Browser Matrix Suite"
    instructions = "Verify layout across all 3 engines"
    engines = @("chromium", "firefox", "webkit")
    priority = 1
    risk_level = "low"
    metadata = @{ domains = @("example.com"); start_url = "https://example.com" }
} | ConvertTo-Json -Depth 6
$matrixRes = Invoke-RestMethod -Method Post -Uri "$base/v1/tasks/matrix" -Headers $creatorHeaders -ContentType "application/json" -Body $matrixBody
$matrixSummary = Invoke-RestMethod -Method Get -Uri "$base/v1/tasks/matrix/$($matrixRes.matrix_id)" -Headers $opHeaders
Write-Host "Matrix $($matrixRes.matrix_id): $($matrixRes.total_tasks) tasks, summary lists $($matrixSummary.tasks.Count)" -ForegroundColor Cyan

Write-Host "v1.5.1 Verification Completed Successfully!" -ForegroundColor Green
```
