# Enterprise Use Cases & Operational Patterns

This document details verified operational patterns and enterprise use cases for BrowserAgent across compliance, infrastructure engineering, security, and agent safety operations.

---

## 1. Operations Readiness Diagnostics
- **Context**: Operator performs shift handoff or cluster maintenance verification.
- **Workflow**:
  1. Operator acquires local developer token or authenticates via OIDC SSO.
  2. Navigates to `/operations` and inspects the **Operations Readiness** diagnostic panel.
  3. Validates database connectivity, message bus partition health, S3/MinIO bucket access, worker pool heartbeats, and DLQ topic status.

---

## 2. Hardened Production Readiness Audit
- **Context**: SRE team audits containerized deployment configurations prior to production promotion.
- **Workflow**:
  1. Renders production-like compose configuration via `docker compose --env-file .env.production.example -f docker-compose.prod.yml config`.
  2. Issues `GET /v1/ops/readiness` with valid bearer credentials.
  3. Verifies `production.status` returns `ready`, confirming disabled local tokens, active RS256 JWKS/OIDC auth, Redis reliability store, Kafka bus, and S3 artifact backend.

---

## 3. Governed Task Lifecycle with Human Approval & Visual Replay
- **Context**: Business operations executes a regulated data retrieval task requiring compliance proof.
- **Workflow**:
  1. Operator selects `Normal planner task` in the Operations Center and submits the task.
  2. Like every task the policy accepts (whatever its risk level), it enters `pending_approval`.
  3. Approver reviews the proposed action plan in the **Task Detail** view.
  4. The **`Approve selected`** button toggles from grey to bright green; the approver clicks to authorize execution.
  5. The task routes to the Kafka queue and runs on a worker through a `browser_guard` governed session (status `executing`, then `completed`).
  6. Operator inspects **Visual Step Replay**, browsing step tabs to review measured durations (ms), DOM summaries, and the screenshot on the step that took it.

---

## 4. S3 Cryptographic Artifact Governance
- **Context**: Organization requires centralized, immutable compliance storage for audit evidence.
- **Workflow**:
  1. Tasks persist screenshots, HTML snapshots, WebM recordings, and storage states to S3/MinIO buckets with SHA-256 integrity checksums.
  2. Users retrieve artifacts via `GET /v1/artifacts/{id}/content`.
  3. The storage layer verifies tenant ownership and enforces path traversal guards, returning HTTP 403 on tenant mismatches.

---

## 5. Dead Letter Queue (DLQ) Bulk Replay & Poison Quarantine
- **Context**: Downstream network interruption causes transient task failures.
- **Workflow**:
  1. Operator inspects failed tasks via `GET /v1/dlq/tasks`.
  2. Initiates bulk recovery by clicking **`Bulk DLQ replay`** or calling `POST /v1/dlq/tasks/bulk-replay`.
  3. For tasks failing due to permanent fatal conditions (poison payloads), the operator triggers `POST /v1/dlq/tasks/{id}/quarantine`.
  4. Quarantined tasks are excluded from bulk replay flows and logged with `task.dlq_quarantined` audit entries.

---

## 6. Production Alerting & Webhook Notifications
- **Context**: Continuous reliability monitoring across background worker fleets.
- **Workflow**:
  1. The AlertEvaluator continuously monitors 7 operational reliability rules (DLQ backlog, failure rates, worker liveness, DB latencies).
  2. When thresholds breach, the alerting center dispatches non-blocking asynchronous notifications to configured Slack/Discord webhooks with a 3-second timeout.
  3. Administrators execute `POST /v1/ops/alerts/test-dispatch` to verify webhook routing and channel delivery.

---

## 7. Distributed Trace Inspection with W3C Propagation
- **Context**: SRE diagnoses step latency anomalies across microservices.
- **Workflow**:
  1. Operator copies the `Trace ID` from a task record and enters it into the **Trace Inspector**.
  2. Queries `GET /v1/ops/traces/{trace_id}`, combining API HTTP spans, Kafka dispatch spans, and Playwright execution spans into a hierarchical tree view.
  3. Pinpoints exact bottleneck steps (e.g., slow DOM locators or network wait conditions).

---

## 8. Scheduled Tasks Engine for Recurring Smoke Tests
- **Context**: Routine inspection of SaaS dashboards and partner portals every morning.
- **Workflow**:
  1. Operator creates a schedule under **Scheduled Tasks** with a 5-field Cron expression (e.g., `0 9 * * *`).
  2. The background scheduler acquires distributed Redis lease locks (`scheduler:lock`, TTL 55s) and dispatches tasks at designated times.
  3. If configured with `concurrency_policy: skip`, overlapping runs are skipped if the previous instance is still executing.
  4. Operators can click **`Run Now`** at any time to trigger an immediate manual inspection run.

---

## 9. Session Vault KMS Envelope Encryption & Credential Governance
- **Context**: Secure reuse of authenticated browser sessions without storing cleartext passwords or cookies.
- **Workflow**:
  1. A login task with `metadata.save_session_as` completes; the session vault serializes cookies and local storage tokens into an encrypted `storage_state`.
  2. Envelope encryption encrypts the payload using AES-256-GCM with a transient DEK, protected by KMS (Local, AWS KMS, or HashiCorp Vault Transit; no fallback keys) and bound to `tenant_id` via AAD.
  3. Later inspection tasks set `metadata.use_session` and open their browser context with the saved state, avoiding repetitive 2FA challenges.
  4. Operators run `POST /v1/sessions/{name}/validate` (**Validate**) to verify KMS integrity, or click **`Revoke`** (`DELETE /v1/sessions/{name}`) to immediately invalidate compromised credentials. A task using a revoked session ends `failed`.

---

## 10. Full-Motion WebM Video Recording & Playback
- **Context**: Auditing complex multi-step browser workflows for regulatory compliance.
- **Workflow**:
  1. Tasks execute with `record_video=True`.
  2. Playwright captures full-resolution browser window screen recordings, compressing them into WebM format upon context teardown.
  3. Video files are persisted to ArtifactStore and streamed via `/v1/tasks/{id}/video` directly to the Operations Center embedded HTML5 player.

---

## 11. OpenTelemetry OTLP Streaming to External APMs
- **Context**: Enterprise-wide observability integration into centralized monitoring stacks (Jaeger, Datadog).
- **Workflow**:
  1. Administrator configures `OTEL_EXPORTER_OTLP_ENDPOINT`.
  2. The background `OtlpBatchSpanExporter` collects spans asynchronously and pushes standard OTLP JSON payloads in batches.
  3. Built-in queue overflow protection safely drops spans if external APM endpoints experience downtime, shielding core automation workflows.

---

## 12. Kubernetes & KEDA Autoscaling Worker Fleet
- **Context**: Handling fluctuating task volumes with cost-effective cloud resource scaling.
- **Workflow**:
  1. Deployed to Kubernetes using `deploy/k8s/` or Helm charts (`deploy/helm/browser-agent/`).
  2. KEDA `ScaledObject` monitors Kafka consumer lag on `agent.tasks.queued`.
  3. As scheduled tasks trigger concurrent runs, KEDA automatically scales worker pods from 1 to 10 replicas, scaling back down once queues drain.

---

## 13. Enterprise OIDC SSO Authorization Code Flow
- **Context**: Single Sign-On (SSO) login with enterprise identity providers (Keycloak, Okta, Azure AD).
- **Workflow**:
  1. Operator clicks **`SSO Login with IdP`** on `/operations`.
  2. The browser initiates PKCE Authorization Code Flow, redirecting to the enterprise IdP with a SHA-256 code challenge and random CSRF state.
  3. Upon successful login, the callback exchanges codes for tokens and sets an HttpOnly, SameSite=Strict `ba_session` cookie.

---

## 14. Priority Queues & Worker Pool Partitioning
- **Context**: Isolating mission-critical incident responses from high-volume batch jobs.
- **Workflow**:
  1. High-priority incident tasks are submitted with `priority: 5`.
  2. The orchestrator routes the task to `agent.tasks.high`.
  3. Dedicated high-priority worker pools consume and execute the task immediately, bypassing queued batch tasks in `agent.tasks.batch`.

---

## 15. Real-Time Telemetry Broadcasting & Online Abort
- **Context**: Operator observes misbehaving or looping automation tasks.
- **Workflow**:
  1. Operator selects the executing task; the **Live Screen & Remote Takeover** card fetches a single-use ticket (`POST /v1/tasks/{id}/live-stream/ticket`, v1.5.1) and streams frames (`WS /v1/tasks/{id}/live-stream?ticket=...`, one frame per action).
  2. If the agent enters an unexpected page or loop, operator clicks **`Abort`** (`POST /v1/tasks/{id}/abort`).
  3. The abort command reaches the worker through the control channel; the session applies it at the start of its next step (an action already running, including a `wait`, is not interrupted), closes the context and the task ends `aborted`.

---

## 16. Deterministic Selector Self-Healing Cascade
- **Context**: Target website deploys an unexpected frontend UI update, altering element IDs or classes.
- **Workflow**:
  1. A step fails to locate `button#login-old`.
  2. The core `HeuristicLocatorResolver` evaluates semantic attributes (`data-testid`, `aria-label`), visible text similarity, and DOM hierarchy.
  3. If similarity reaches `SELF_HEALING_THRESHOLD` (default `0.65`), the session re-checks policy for the healed target and completes the step; otherwise the step fails and the task ends `failed`.
  4. The recovery is audited as `guard.action.healed` and `task.self_healed` and shown with a `⚡ Healed` badge in Visual Step Replay.

---

## 17. Bidirectional Remote Takeover (HITL) for CAPTCHA Resolution
- **Context**: Autonomous agent encounters an interactive Cloudflare Turnstile, hCaptcha, or SMS OTP verification wall.
- **Workflow**:
  1. Operator notices the challenge in the live stream and clicks **`Pause & Take Over (HITL)`** (`POST /v1/tasks/{id}/pause`).
  2. The session pauses at the start of its next step (a running action is not interrupted) and keeps sending a live frame every second.
  3. Operator clicks the challenge checkbox directly on the live frame (`action: click`) or types an SMS verification code into the `Type text to send to page...` input and presses **`Send Keys`** (`action: type`, recorded as `[SECRET]`).
  4. After resolving the barrier, operator clicks **`Resume Automation`** (`POST /v1/tasks/{id}/resume`).
  5. Automation resumes, with the intervention duration audited (`guard.control.resumed`) and `task.human_intervened = True`. Without a resume within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` the task is aborted.

---

## 18. Cross-Browser Matrix Execution & Layout Verification
- **Context**: QA engineers verifying checkout flow compatibility across different rendering engines.
- **Workflow**:
  1. Engineer clicks **`Fan-out Matrix`** (`POST /v1/tasks/matrix`).
  2. The system generates three linked tasks sharing a `matrix_id`, dispatched across Chromium, Firefox, and WebKit.
  3. Workers execute the instructions concurrently on distinct browser engines.
  4. Engineer reviews the **Cross-Browser Matrix Execution** panel, comparing rendering discrepancies, execution times, and verdicts.

---

## 19. Zero-Trust Dynamic DLP (Data Loss Prevention)
- **Context**: Tasks handling credentials or sensitive tokens must prevent cleartext leakage into screenshots, videos, or external APM spans.
- **Workflow**:
  1. The governed session installs a CSS blur (`filter: blur(8px)`) as a context init script on `input[type="password"]` and the other `DEFAULT_MASK_SELECTORS`, before first paint, in every page and frame.
  2. Live stream frames, WebM recordings, and screenshots capture blurred pixels at the source.
  3. Regex filters scrub Bearer tokens, OpenAI API keys (`sk-...`), and AWS keys from metadata, replacing them with sanitized placeholders.

---

## 20. Multi-Cluster Scheduling Federation Disaster Recovery
- **Context**: High-availability scheduling across multi-region clusters (e.g., Tokyo Primary and Osaka Standby).
- **Workflow**:
  1. The Tokyo leader node sends heartbeats (`POST /v1/ops/federation/heartbeat`, every `FEDERATION_HEARTBEAT_INTERVAL_SECONDS`, default 10 s). The registry and the leader lease live in the API process memory (`ClusterFederationManager`); there is no Redis lease.
  2. If the Tokyo cluster experiences network isolation, its heartbeats stop.
  3. Once the leader's last heartbeat is older than `FEDERATION_LEASE_TTL_SECONDS` (default 30 s), the next election check promotes a healthy standby (Osaka).
  4. SREs can manually trigger leadership migrations via **`Re-elect`** (`POST /v1/ops/federation/re-election`) for maintenance drills.

---

## 21. Caller-Supplied Multi-Step Plan (v1.5.0)
- **Context**: An integration knows exactly which steps to run and does not want the heuristic planner.
- **Workflow**:
  1. The client submits `POST /v1/tasks` with `metadata.plan`, e.g. `goto https://example.com` → `wait 500 ms` → `extract_text h1` → `screenshot` → `wait 200 ms`, and `metadata.domains: ["example.com"]`.
  2. The API validates the plan (`422` with every error if invalid) and checks each `goto` URL against `ALLOWLIST_DOMAINS` (`blocked`, `plan url not allowlisted`, if outside). The task enters `pending_approval` with `metadata.planner.source = "caller"`.
  3. After **Approve selected**, the worker runs exactly these steps through the governed session: no planner, no fallback. Step rows appear live with measured durations; only the `screenshot` step links a screenshot; `extract_text` stores its text in the step's `output_data.value`.
  4. If a step cannot run (e.g., the selector does not exist), the task ends `failed` with `metadata.error.step_no`, no retry and no DLQ entry.
  5. Plans are stored in plaintext: the plan never contains passwords or tokens (see the next case for logins).

---

## 22. Login by Human Takeover, Reuse Through the Session Vault (v1.5.0)
- **Context**: A portal requires a password and 2FA, but credentials must never appear in a plan, metadata or audit log.
- **Workflow**:
  1. Submit a login task whose plan opens the login page and then gives an operator time, as several short waits (e.g., `goto https://portal.example.com/login` followed by twelve `wait 5000` steps), with `metadata.save_session_as: "portal-admin"`. Control commands apply at the start of the next step, so short waits let a pause take effect within seconds. Approve it.
  2. While it runs, the operator presses **Pause & Take Over (HITL)**, clicks the fields on the live frame, types the password and OTP with **Send Keys** (recorded only as `[SECRET]` plus length; password fields are blurred in every frame), then presses **Resume Automation**.
  3. When the task completes, the session vault encrypts the browser `storage_state` under the configured KMS (no fallback keys) and stores it as a `storage_state` artifact named `portal-admin`.
  4. Later inspection tasks set `metadata.use_session: "portal-admin"` and start already logged in.
  5. Operators check it with **Validate** in **Session Vault**; **Revoke** (admin) makes every later task using it end `failed` (`VaultError`). After a KMS change, sessions that no longer decrypt are listed as `invalid` and must be re-created this way.

---

## 23. Approving a Single Payment Click (v1.5.1)
- **Context**: A finance team automates a supplier-portal payment run. Everything up to the final **Pay now** click may run unattended, but the click itself moves money and must be confirmed by a person, at the moment it happens, against what is actually on screen.
- **Workflow**:
  1. The integration submits `POST /v1/tasks` with a caller plan, e.g. `goto https://portal.example.com/payments/batch/1042` → `select #currency` value `EUR` → `fill #reference` value `INV-1042` → `wait_for #pay-now` with `timeout_ms: 10000` → `click #pay-now` with `"require_approval": true` → `wait_for .payment-confirmation` → `screenshot`. Any value that should not appear in events (for example an internal approval code) is a `fill` with `"secret": true`.
  2. An approver approves the task as usual (**Approve selected**). The worker runs the first steps without stopping.
  3. Before step 5 the session stops: the step shows `Approval: pending` and the **Action Approval** panel shows `Step 5 is waiting for approval.`, Kind `click`, Target `#pay-now`, the current URL, Reason `plan step requires approval` and an `Expires in …s` countdown (`ACTION_APPROVAL_TIMEOUT_SECONDS`, default 300). A `secret` value appears only as `[SECRET]` (the API adds its length as `value_length`).
  4. The approver checks the live frame (amount, beneficiary), types a note such as `Checked against INV-1042` and presses **Approve Action** (`POST /v1/tasks/{id}/action-approval/{request_id}`). The click runs, the task completes, the audit shows `task.action_approved` with the note and Visual Step Replay shows `Approval: approved by approver@example.com — Checked against INV-1042`.
  5. If the page looks wrong, **Deny Action** ends the task `failed` (`ApprovalDenied`, no retry, no DLQ) without clicking; no decision within the timeout ends it `failed` (`ApprovalTimeout`); an operator's **Abort** during the wait ends it `aborted`. A second approver pressing a button after the first decision gets `This action is no longer waiting.` (`409`): the decision is bound to the `request_id` that was shown.
  6. With `SELF_HEALING_ON_HEAL=require_approval`, the same panel also appears whenever the session had to heal a broken selector, showing the original target, the healed one, the strategy and the confidence, so a click never lands on a substitute element unseen.
