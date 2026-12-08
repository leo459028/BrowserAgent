# BrowserAgent

<div align="center">

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python Version](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI Status](https://img.shields.io/badge/CI-Passing-brightgreen.svg)](https://github.com/leo459028/BrowserAgent/actions)
[![AI Agent Safety](https://img.shields.io/badge/AI_Safety-Strict_HITL_%26_DLP-success.svg)](#core-safety-pillars)
[![Architecture](https://img.shields.io/badge/Architecture-Event--Driven-orange.svg)](#architecture-overview)
[![Deployment](https://img.shields.io/badge/Deploy-Docker_%7C_K8s_%7C_Helm-blueviolet.svg)](#quick-start)

**The Enterprise Open-Source Platform for Safe, Auditable, and Human-in-the-Loop Browser Agents**

*Bridging autonomous AI agency and rigorous operational governance with real-time remote takeover, zero-trust DLP masking, KMS session vaults, and full-fidelity observability.*

[Operations Center Preview](#operations-center) • [Architecture](#architecture-overview) • [Quick Start](#quick-start) • [Agent Safety Pillars](#core-safety-pillars) • [Documentation](DOCS/OVERVIEW.md)

</div>

---

## What is BrowserAgent?

Autonomous browser agents possess immense potential for automating repetitive web workflows—such as inspecting partner portals, auditing SaaS dashboards, extracting regulated reports, and performing production smoke tests. However, deploying unconstrained AI agents in enterprise environments introduces critical risks: **prompt injection vulnerabilities, unauthorized high-risk actions, unmasked credential leakage, and silent execution failures**.

**BrowserAgent (v1.5.1)** solves this fundamental safety dilemma. Rather than treating browser automation as a black-box script, BrowserAgent provides an enterprise-grade control plane that enforces **strict human-in-the-loop (HITL) gates, zero-trust data loss prevention (DLP), cryptographic credential governance, and full-fidelity execution replay**.

Every browser action is governed, audited, observable, and instantly interruptible by human operators. Since v1.5.0 the worker executes every task through the `browser_guard` core (`GovernedSession`): the same allowlist, DLP, control channel, self-healing and Session Vault code paths run in the platform and in the standalone library. v1.5.1 hardens it: tasks of a crashed worker are recovered, a run that lost its task cannot overwrite it, the live stream is ticket-authenticated, and single actions (a payment click, a form submit) can require an operator's approval.

---

## Core Safety Pillars

```
+-----------------------------------------------------------------------------------+
|                            AI AGENT SAFETY BOUNDARY                               |
+-----------------------------------------------------------------------------------+
|  [ Risk Evaluation Gate ]  -->  [ Zero-Trust Dynamic DLP ]  -->  [ Session Vault ]  |
|   (Low / Med / High / Crit)      (CSS Blurring & Redaction)      (KMS Envelope Enc) |
+-----------------------------------------------------------------------------------+
|  [ Bidirectional Remote Takeover ]  <====>  [ Deterministic Heuristic Healing ]   |
|   (Interactive Pause/Click/Type)             (DOM Multi-attribute Similarity)     |
+-----------------------------------------------------------------------------------+
```

### 1. Bidirectional Remote Takeover (HITL)
High-risk operations and complex validation barriers (such as CAPTCHAs, 2FA challenges, or irreversible financial actions) should not be blindly entrusted to autonomous agents. BrowserAgent provides a low-latency bidirectional WebSocket control channel (`WS /v1/tasks/{id}/live-stream` & `POST /v1/tasks/{id}/interact`), allowing human operators to:
- Pause live execution at any moment (`POST /v1/tasks/{id}/pause`).
- Remotely interact with the browser canvas via mouse clicks and keyboard typing.
- Safely resume automation (`POST /v1/tasks/{id}/resume`) once the barrier is cleared, with every second of human intervention recorded in audit trails.

Commands travel through a Redis control channel (`ba:control:{task_id}`) to the worker's `GovernedSession`, so API and worker may run in different containers. If Redis is unreachable, the control routes answer `503 control channel unavailable`. A pause that is not resumed within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` aborts the task.

Since v1.5.1 the live-stream socket requires a single-use ticket (`POST /v1/tasks/{id}/live-stream/ticket`, 30 s) and an allowed `Origin`; a refused socket closes with `4401`. A plan step marked `"require_approval": true` stops before its action until an approver presses **Approve Action** or **Deny Action** in the **Action Approval** panel (`GET/POST /v1/tasks/{id}/action-approval[/{request_id}]`); the decision binds to the `request_id` shown, and no decision within `ACTION_APPROVAL_TIMEOUT_SECONDS` fails the task.

### 2. Zero-Trust Dynamic Data Loss Prevention (DLP)
Prevents sensitive enterprise data from leaking into execution artifacts, screenshots, logs, or external models:
- **Pixel-Level Blurring**: A context-level init script injects CSS blur masks (`filter: blur(8px)`) on password fields and `DEFAULT_MASK_SELECTORS` before first paint, so screenshots, video and live frames never show them.
- **Regex Secret Redaction**: Every `browser_guard` event (and so every `guard.*` audit row) is redacted for Bearer tokens, API keys and secrets; values typed with `secret=True` are never recorded.

### 3. Cryptographic Session Vault (KMS Envelope Encryption)
Eliminates cleartext credential storage for authenticated browser sessions. Browser storage states (`cookies`, `localStorage`, `sessionStorage`) are encrypted at rest using AES-256-GCM envelope encryption backed by:
- **Local Keystore** (`KMS_MASTER_KEY`, exactly 32 bytes)
- **AWS KMS** (`kms:GenerateDataKey`, `kms:Decrypt`)
- **HashiCorp Vault** (Transit Secrets Engine: `transit/datakey/plaintext/{key}` and `transit/decrypt/{key}`)
- Enforces strict tenant isolation using `tenant_id` as Additional Authenticated Data (AAD) to prevent cross-tenant token substitution.
- **Fails closed**: providers have no fallback key. Any KMS failure raises `KmsError`; unencrypted (plaintext) sessions are rejected.

### 4. Cross-Browser Matrix Execution Engine
Natively supports concurrent execution across **Chromium**, **Firefox**, and **WebKit** (`POST /v1/tasks/matrix`). Aggregates cross-engine verdicts, duration deltas, rendering screenshots, and self-healing events in a single unified comparison view.

### 5. Deterministic Heuristic Self-Healing
Websites change dynamically. Rather than calling external, unconstrained, high-latency vision LLMs that could introduce unpredictability, BrowserAgent implements a local multi-tier heuristic cascade (semantic roles, text content, and DOM structural similarity) to recover broken selectors deterministically and safely. The acceptance threshold is `SELF_HEALING_THRESHOLD` (default `0.65`).

### 6. Caller-Supplied Plans
`POST /v1/tasks` accepts `metadata.plan`, a list of steps (`goto`, `click`, `fill`, `press`, `wait`, `extract_text`, `screenshot`, and since v1.5.1 `select` and `wait_for` with optional `timeout_ms`; any step may set `require_approval`, and a `fill` / `select` may set `secret` to keep its value out of events, audits and the approval panel). The plan is validated at submission (`422` with every error), every `goto` URL must pass the allowlist, and the worker executes it step by step with no planner fallback. Plans are stored in plaintext: never put credentials in a plan.

### 7. Self-Recovering Worker Fleet (v1.5.1)
A worker that dies mid-task no longer strands it. Once the task lock expires, the stuck-task reaper (run by idle workers, or on demand with **Recover Stuck Tasks** / `POST /v1/ops/tasks/recover-stuck`) returns the task to `queued` (`task.recovered`), up to `MAX_TASK_RETRIES` times before the DLQ. Every run carries a `run_id` fencing token: a run that lost its lock is aborted and its writes are discarded (`task.stale_run_discarded`).

---

## Architecture Overview

BrowserAgent is built upon a decoupled, event-driven microservices architecture designed for resilience and horizontal scalability:

```
                                  +-----------------------------+
                                  |   Enterprise Operators /    |
                                  |     Identity Provider       |
                                  +--------------+--------------+
                                                 | (OIDC PKCE / JWKS)
                                                 v
+-----------------------------------------------------------------------------------------------+
|                                    API CONTROL PLANE (FastAPI)                                 |
|  - Auth & RBAC (Creator / Approver / Operator / Admin)    - Task Lifecycle & Approval Gates    |
|  - Scheduled Tasks Dispatcher (Cron & Redis Lock)         - KMS Cryptographic Session Vault   |
|  - Production Alerting Center (7 Real-time Rules)         - Distributed Tracing (OTEL OTLP)   |
|  - Live WebSocket Streamer & Takeover Controller          - Operations Center (/operations)   |
+------------------------------------------------+----------------------------------------------+
                                                 |
                   +-----------------------------+-----------------------------+
                   | (Task Events)                                             | (Telemetry)
                   v                                                           v
       +-----------------------+                                   +-----------------------+
       |   Apache Kafka Bus    |                                   |  PostgreSQL / Redis   |
       | agent.tasks.{high,    |                                   | Metadata, Idempotency,|
       |   queued, batch, dlq} |                                   | Distributed Leases    |
       +-----------+-----------+                                   +-----------------------+
                   |
                   | (Priority Partitioning)
                   v
+-----------------------------------------------------------------------------------------------+
|                                    WORKER EXECUTION FLEET                                     |
|  - browser_guard GovernedSession per task (allowlist, DLP, control, vault, healing)           |
|  - Playwright Multi-Engine Runner (Chromium / Firefox / WebKit)                               |
|  - Zero-Trust Dynamic DLP Masking & Regex Redaction                                           |
|  - Heuristic DOM Selector Self-Healing Cascade                                                |
|  - Full-Motion WebM Video Recorder & Frame Streamer                                           |
|  - S3 / MinIO Encrypted Artifact Store                                                        |
+-----------------------------------------------------------------------------------------------+
```

For the full architectural specification and component interaction diagrams, see [DOCS/ARCHITECTURE.md](DOCS/ARCHITECTURE.md).

Architecture Diagram:
![BrowserAgent Architecture](DOCS/assets/browseragent-architecture-v1.4en.png)

---

## Operations Center

The primary operational hub is accessible at:
```text
http://localhost:8000/operations
```

The **Operations Center** consolidates all governance, safety, and telemetry workflows into a single responsive dashboard:
- **Task Lifecycle & Approvals**: View pending tasks, risk evaluations, and perform one-click approvals.
- **Interactive Remote Takeover (HITL)**: Stream live browser canvases via WebSockets, pause runs, click elements, and inject keystrokes in real time.
- **Cross-Browser Matrix Comparison**: Compare execution times, verdicts, and screenshots across Chromium, Firefox, and WebKit.
- **Production Readiness & Health**: Real-time status checks for DB, Kafka, Redis, S3/MinIO, Worker identities, and OIDC auth modes.
- **Production Alerting Center**: 7 real-time rule evaluations with non-blocking asynchronous Webhook dispatch (Slack/Discord).
- **Execution Video & Step Replay**: WebM full-session video player with step-level DOM diffs, execution timing, screenshot thumbnails and (v1.5.1) the `Approval:` line of approved or denied steps.
- **Action Approval** (v1.5.1): the action waiting for approval with its real target, redacted value, URL and countdown; **Approve Action** / **Deny Action** with an optional note.
- **Distributed Trace Inspector**: Cross-process span hierarchy visualization with W3C `traceparent` context propagation.
- **Dead Letter Queue (DLQ) & Quarantine**: Replay failed tasks individually or in bulk, isolate toxic payloads into quarantine, and (v1.5.1) **Recover Stuck Tasks**.

---

## Quick Start

### 1. Run with Docker Compose (Recommended)

Clone the repository and spin up the stack (API, Worker, PostgreSQL, Kafka, Redis; artifacts on a shared local volume):

```bash
# Clone the repository
git clone https://github.com/leo459028/BrowserAgent.git
cd BrowserAgent

# Configure environment variables
cp .env.example .env

# Build and start services
docker compose up -d --build

# Optional: S3 artifact backend with MinIO
# docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build
```

Access the Operations Center at:
```text
http://localhost:8000/operations
```

Health check verification:
```bash
curl http://localhost:8000/healthz
curl http://localhost:8000/readyz
```

### 2. Local Python Development Setup

If running without Docker containers:

```bash
# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .\.venv\Scripts\Activate.ps1

# Install dependencies and Playwright browsers
pip install --upgrade pip
pip install -r requirements.txt
playwright install --with-deps chromium firefox webkit

# Run tests
pytest -q
```

---

## API Usage Examples

### 1. Acquire Local Developer Token
```bash
TOKEN=$(curl -s -X POST http://localhost:8000/v1/auth/local-token \
  -H "Content-Type: application/json" \
  -d '{"role":"creator"}' | jq -r .access_token)
```

### 2. Submit a Governed Browser Task
```bash
curl -X POST http://localhost:8000/v1/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: task-audit-demo-001" \
  -d '{
    "title": "Audit Internal Portal",
    "instructions": "Navigate to the partner dashboard and capture compliance proof.",
    "priority": 1,
    "risk_level": "medium",
    "browser_engine": "chromium",
    "metadata": {
      "domains": ["example.com"],
      "start_url": "https://example.com"
    }
  }'
```

Every accepted task enters `pending_approval`; an `approver` or `admin` approves it with `POST /v1/tasks/{id}/approve`.

### 2b. Submit a Task with a Caller-Supplied Plan
```bash
curl -X POST http://localhost:8000/v1/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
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
  }'
```

An invalid plan returns `422` with `{"detail": {"message": "invalid plan", "errors": [{"step_no", "action", "message"}]}}`.

### 3. Dispatch a Multi-Browser Matrix Task
```bash
curl -X POST http://localhost:8000/v1/tasks/matrix \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Cross-Engine Layout Verification",
    "instructions": "Render the public landing page across all major browser engines.",
    "engines": ["chromium", "firefox", "webkit"],
    "metadata": {
      "start_url": "https://example.com"
    }
  }'
```

---

## Use as a Library (`browser_guard`)

The governance layer is also available as an importable Python package, `browser_guard`, that runs with **no Docker, database, Redis or Kafka**. It wraps your own Playwright automation: one `GovernedSession` owns a browser context, installs context-wide guards (domain allowlist on every navigation, DLP mask before first paint, service workers blocked) and sends every action through one gate (control, budget, policy, approval, execute, record), emitting a redacted event log as it happens.

```bash
pip install -e .                       # core dependencies only: playwright, cryptography
playwright install chromium firefox webkit
python examples/governed_session_demo.py   # prints the recorded event log; exit code 0
```

```python
import asyncio
from browser_guard import (ApprovalOutcome, CallbackApprovalGate, GovernedSession, Rule,
                           RulePolicy, SessionConfig)

async def approve(request, decision, state):
    return ApprovalOutcome(True, approver="me")

async def main():
    config = SessionConfig(
        allow_domains=["example.com"],                       # [] denies all, ["*"] allows all
        policy=RulePolicy([Rule("pay", "require_approval", kind="click", text_matches=r"(?i)submit|pay")]),
        approval_gate=CallbackApprovalGate(approve),         # default gate denies
    )
    async with GovernedSession.open(config) as gs:
        await gs.goto("https://example.com/login")
        await gs.fill("#user", "alice")
        await gs.fill("#pass", "s3cret", secret=True)        # never recorded
        await gs.click("button[type=submit]")                # rule -> approval gate
        obs = await gs.observe()                             # redacted, untrusted=True

asyncio.run(main())
```

`gs.raw_page()` returns the real Playwright page for anything the action API does not cover; the session then records `raw.accessed` and every later event carries `action_level_governed: false`, while the context-level guards keep applying to browser navigations (not to `page.request` API calls or WebSockets). See [DOCS/ARCHITECTURE.md](DOCS/ARCHITECTURE.md#governed-session-core-browser_guard) and [DOCS/CONFIGURATION.md](DOCS/CONFIGURATION.md#browser_guard-sessionconfig).

> **Status (v1.5.1):** Phase 1 (the standalone core) and Phase 2 (the platform worker runs on `browser_guard`) are delivered; v1.5.1 hardens the platform.

---

## Breaking Changes in v1.5.1

- **The live-stream WebSocket requires a ticket.** Fetch one with `POST /v1/tasks/{id}/live-stream/ticket` and open `WS /v1/tasks/{id}/live-stream?ticket=<ticket>`; without it the socket is closed with `4401`. Behind a proxy that rewrites `Host`, set `LIVE_STREAM_ALLOWED_ORIGINS` to the public origin. The Operations Center does this automatically.
- **`GET /v1/ops/dlp/status`** no longer returns `masked_elements_count` and `redacted_strings_count` (nothing drove them); it returns `masked_tasks_count`.

## Breaking Changes in v1.5.0

- **Empty `ALLOWLIST_DOMAINS` now blocks everything.** Set the domains you need, or `*` to allow all hosts explicitly. `/readyz` reports `checks.allowlist.ready: false` and status `degraded` when it is empty.
- **Vault sessions must be re-created** if they were created under `KMS_PROVIDER=vault`, under `aws` while AWS was unreachable, under a local key that is not exactly 32 bytes, or stored unencrypted. Such sessions no longer decrypt; `GET /v1/sessions` lists them with `status: "invalid"` and an `invalid_reason`.
- **A failed step now fails the task.** A deterministic failure (selector not found, navigation blocked, policy denial, invalid caller plan, vault error) ends the task `failed` with no retry and no DLQ entry.
- **Steps no longer share one screenshot.** Each step links only the screenshot its own action produced; most steps have none.

---

## Verification & Testing Suite

BrowserAgent includes a comprehensive automated test suite consisting of **72 modules and 488 tests** (collected; including 14 `browser_guard` core modules with 128 tests under `tests/core/` and 28 platform-on-core modules with 257 tests under `tests/platform/`; 25 Redis tests need `TEST_REDIS_URL` and 4 Vault tests need `TEST_VAULT_ADDR` / `TEST_VAULT_TOKEN`, otherwise they skip) covering authentication, cryptographic storage, Kafka flows, Playwright execution, UI rendering, the governed session core and the worker running on it:

```bash
# Execute full test suite
pytest -q

# Core library tests only (real Chromium, Firefox and WebKit against a local site)
pytest tests/core -q

# Platform-on-core tests (SQLite; Redis cases need TEST_REDIS_URL, the Vault case a Vault dev server)
pytest tests/platform -q

# Run Python compilation verification
python -m compileall src tests worker alembic

# Check git whitespace compliance
git diff --check
```

For actual verification benchmarks and test outputs, refer to [DOCS/TEST_REPORT.md](DOCS/TEST_REPORT.md).

---

## Kubernetes & Enterprise Helm 3 Deployment

Production manifests and Helm charts are provided under `deploy/`:

```bash
# Validate Kubernetes Kustomize manifests
kubectl kustomize deploy/k8s/

# Lint and template the Helm Chart
helm lint deploy/helm/browser-agent
helm template deploy/helm/browser-agent
```

For automated GitOps deployment, an ArgoCD application manifest is provided at `deploy/gitops/argocd-application.yaml`.

---

## Documentation Index

| Document | Focus Area |
| :--- | :--- |
| **[DOCS/OVERVIEW.md](DOCS/OVERVIEW.md)** | Architectural summary, milestone evolution, and documentation map |
| **[DOCS/API.md](DOCS/API.md)** | Complete OpenAPI specifications, payloads, responses, and RBAC matrix |
| **[DOCS/ARCHITECTURE.md](DOCS/ARCHITECTURE.md)** | Deep-dive system architecture, state machines, and sequence flows |
| **[DOCS/CONFIGURATION.md](DOCS/CONFIGURATION.md)** | Environment variable reference, secrets management, and Helm values |
| **[DOCS/DATA_MODEL.md](DOCS/DATA_MODEL.md)** | Database schemas, SQLAlchemy models, and metadata contracts |
| **[DOCS/SECURITY_AND_POLICY.md](DOCS/SECURITY_AND_POLICY.md)** | Threat models, Zero-Trust DLP, RBAC boundaries, and KMS key governance |
| **[DOCS/OBSERVABILITY.md](DOCS/OBSERVABILITY.md)** | OpenTelemetry tracing, Prometheus metrics, alerting rules, and audit trails |
| **[DOCS/USE_CASES.md](DOCS/USE_CASES.md)** | Enterprise real-world patterns (HITL CAPTCHA, Cross-browser matrix, DLP) |
| **[DOCS/RUNBOOK.md](DOCS/RUNBOOK.md)** | SRE operations runbook, cluster failover procedures, and troubleshooting |
| **[DOCS/DEVELOPMENT.md](DOCS/DEVELOPMENT.md)** | Local development environment setup, mock backends, and debugging guide |
| **[DOCS/manual_test.md](DOCS/manual_test.md)** | Step-by-step UI manual testing guide, checklist, and verification scripts |
| **[DOCS/TEST_REPORT.md](DOCS/TEST_REPORT.md)** | Verified test execution logs, coverage metrics, and platform readiness |
| **[DOCS/ROADMAP.md](DOCS/ROADMAP.md)** | Release milestones (v1.0 through v1.5.1) and future candidate roadmap |

---

## Open Source Community & Governance

BrowserAgent is open-source software licensed under the **[Apache License 2.0](LICENSE)**.

- **[Contributing Guidelines](CONTRIBUTING.md)**: Guidelines for opening issues, PR conventions, and code review.
- **[Code of Conduct](CODE_OF_CONDUCT.md)**: Community standards and enforcement guidelines.
- **[Security Policy](SECURITY.md)**: Vulnerability disclosure and AI agent safety reporting channels.

---

<div align="center">
<sub>Built with precision for safe, auditable, and production-ready browser agent workflows.</sub>
</div>
