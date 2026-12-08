# Operations Center Manual Testing Guide (v1.5.0)

This manual testing guide provides end-to-end operational instructions for verifying the **BrowserAgent Operations Center** on v1.5.0, where the worker runs every task through the `browser_guard` governed session core.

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

Expected: `status` `ready`, `checks.allowlist.ready` `true` (`domains_count` 2 with the default `example.com,example.org`), `checks.kms.ready` `true`.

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
function New-PlanTask($title, $plan, $extra = @{}) {
    $metadata = @{ domains = @("example.com"); plan = $plan } + $extra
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
- **Title**: `Browser Agent v1.4 Operations Center (維運中心)` (the template title is unchanged in v1.5.0).
- **System Alert Badge** (`#system-alert-badge`): `All Systems Normal` or an alerting state from `GET /v1/ops/alerts`.
- **Vault KMS Badge** (`#vault-kms-badge`): `Vault: KMS (AES-256-GCM)`. This badge is static; the real KMS state is `GET /v1/ops/kms/status` (`active` / `unavailable`) and `/readyz` `checks.kms`.
- **DLP Badge** (`#dlp-shield-badge`): `DLP: Shielded (n)`.
- **Federation Badge** (`#cluster-fed-badge`): `Federation: Leader (healthy/total)` or `Follower`.
- **OIDC Badge** (`#oidc-sso-badge`): `OIDC: Ready`, and the **SSO Login with IdP** button.
- **OTLP Badge** (`#otlp-stream-badge`): `OTLP: Ready` or `OTLP: Streaming (n)`.
- **Platform Badge** (`#k8s-platform-badge`): `Platform: Docker / Standalone` under Compose, `Platform: Kubernetes (K8s)` in a cluster.
- **Identity / RBAC**: the `#active-role` selector switches between `creator`, `approver`, `operator` and `admin`; **Try operator create** shows a `403`.

---

## v1.5.0 Walkthrough (Platform on the Core)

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
- **Scheduled Tasks (Cron Engine)**: **Create Schedule** (e.g., `*/5 * * * *` with the default template), **Run Now** creates a task, **Evaluate Due** runs. Known issue (pre-existing, also on v1.4.2): the schedule **Pause** / **Resume** button sends the request as `operator`, while `PATCH /v1/scheduled-tasks/{id}` requires `creator` or `admin`, so it returns `403 insufficient role`; toggle `is_active` through the API as `creator` or `admin` instead.
- **Production Alerting Center**: **Refresh**, **Test Dispatch** reports the dispatch result.
- **Trace Inspector**: as in Step 5.
- **Reliability / DLQ**: **Refresh DLQ**; replay and quarantine work for an infrastructure-failed task (if any).
- **Metrics**: the card loads (`GET /metrics`).
- **Planner / SkillHub**: **Register built-in skills**, then the `SkillHub resolved task` and `SkillHub missing task` scenarios.
- **Cross-Browser Matrix Execution**: in **Create Task** press **Fan-out Matrix**; approve the three tasks; the matrix table (**Refresh**) shows Chromium, Firefox and WebKit results.
- Existing scenarios: `Normal planner task`, `Fallback planner task`, `SkillHub resolved task`, `SkillHub missing task` run as before; `Blocked-domain task` ends `blocked` (`domain not allowlisted`).

### Step 10: Smoke script
Run the PowerShell script at the end of this guide; it must print `v1.5.0 Verification Completed Successfully!`.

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

---

## Minimum Acceptance Checklist

- [ ] `/readyz` returns `ready` with `checks.allowlist.ready` and `checks.kms.ready` true.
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

Execute the following PowerShell script (Windows PowerShell 5.1 or later) against the running Compose stack to verify the core v1.5.0 endpoints:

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
Write-Host "DLP Status: $($dlpStatus.status), Active Rules: $($dlpStatus.active_rules.Count)" -ForegroundColor Cyan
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

Write-Host "v1.5.0 Verification Completed Successfully!" -ForegroundColor Green
```
