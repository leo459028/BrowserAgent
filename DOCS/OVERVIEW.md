# Overview

`BrowserAgent` is an enterprise-grade platform currently at **v1.5.1** (hardening of v1.5.0, where the platform worker runs every task through the `browser_guard` governed session core), built on **v1.4.2: Bidirectional Remote Takeover (HITL), Cross-Browser Matrix Execution (Chromium/Firefox/WebKit), Zero-Trust Dynamic DLP, Multi-Cluster Federation & Operations Center**.

This platform integrates an API control plane, asynchronous worker fleet, cryptographic artifact and session governance, multi-tier Auth/RBAC, reliability primitives, production readiness gates, end-to-end distributed tracing, production alerting, visual step replay, scheduled task dispatching, full-motion WebM session recording, OpenTelemetry OTLP batch export, and Kubernetes/Helm deployment blueprints into an auditable operations and automation center.

---

## Release Milestones & Version Highlights

- **v0.1 – v0.6**: Established the foundational browser task lifecycle, human-in-the-loop approval gates, artifact storage governance, Planner/SkillHub metadata contracts, Auth/RBAC, idempotency keys, rate limiting, distributed worker locking, and DLQ replay.
- **v1.0**: Introduced the **Operations Center** (`/operations`), Operations Readiness audits, optional JWKS token verification, MinIO/S3 artifact backends, bulk DLQ replay, poisonous task quarantine, and Replay-Lite execution timelines.
- **v1.1**: Added Docker Compose Production Readiness validation, OIDC discovery, end-to-end distributed tracing (W3C `traceparent` context propagation and span call graphs), Production Alerting Center (7 real-time operational rules with non-blocking webhook dispatch), and Visual Step Replay (step navigation tabs with real-time DOM summaries and screenshot thumbnail previews).
- **v1.2**: Added the Scheduled Tasks dispatching engine (5-field Cron parsing, distributed Redis lease locks, anti-reentrancy policies), Session Vault (Playwright `storage_state` browser credential governance, automated cross-task injection, one-click revocation), full-motion WebM video recording and playback, OpenTelemetry OTLP batch export (background asynchronous span streaming to APMs), and production Kubernetes manifests (`deploy/k8s/`) with KEDA Kafka autoscaling blueprints.
- **v1.3**: Added Enterprise OIDC Authorization Code Flow (PKCE, state validation, HttpOnly `ba_session` cookies, frontend SSO login), Session Vault KMS envelope encryption (Local, AWS KMS, and HashiCorp Vault drivers with AES-256-GCM and tenant isolation), Heuristic DOM Selector Self-Healing (semantic, text, and structural similarity fallback cascade), multi-priority weighted queues (`agent.tasks.high`, `agent.tasks.queued`, `agent.tasks.batch`), live browser WebSocket frame broadcasting (`WS /v1/tasks/{id}/live-stream`), online task abortion (`POST /v1/tasks/{id}/abort`), and Enterprise Helm 3 Chart packages with ArgoCD GitOps blueprints.
- **v1.4**: Introduced Bidirectional Remote Takeover & HITL (reverse control channel, execution pausing, remote mouse/keyboard injection, human intervention audit tracking), Cross-Browser Matrix Execution Engine (Chromium, Firefox, and WebKit multi-engine dispatch and aggregated comparison), Zero-Trust Dynamic DLP (CSS blur masking on password fields, Bearer token/API key regex redaction, recursive metadata scrubbing), Multi-Cluster Federation & Failover (distributed heartbeat leases, leader election, split-brain protection, `/v1/ops/federation/re-election`), and Operations Center v1.4 UI enhancements.
- **v1.5.0-alpha.1 (pre-release)** — `browser_guard` core (Phase 1, on top of v1.4.2): Governance extracted into an importable, infrastructure-free library (`src/browser_guard/`): one action gate, context-level allowlist and DLP guards, live redacted event log, human control, session vault.
- **v1.5.0** — Platform on the core (Phase 2): the worker executes each task through a `GovernedSession` (`src/browser_agent/execution/`); step rows written live with measured durations and `attempt`; each step links only its own screenshot; `guard.*` audit trail; deterministic step failures end the task `failed` (no retry, no DLQ); Redis control channel and live hub so pause / takeover / abort / live view cross API and worker containers (`503` when Redis is down); validated caller-supplied plans (`422`); empty allowlist denies all, `*` allows all; KMS providers fail closed with a real Vault Transit driver; `/readyz` configuration checks; trace artifacts restricted to operator/admin.
- **v1.5.1 (Current)** — Hardening: stuck-task reaper (`task.recovered`, **Recover Stuck Tasks**, `browser_agent_tasks_recovered_total`); run ownership with `reliability.run_id` fencing and abort on lock loss (`task.stale_run_discarded`); ticket-authenticated live-stream WebSocket with Origin check (close `4401`, `task.live_stream_denied`); action-level approval (`require_approval` step flag, `SELF_HEALING_ON_HEAL`, **Approve Action** / **Deny Action**); plan actions `select` and `wait_for`, `secret` step flag; checkpoint after the last step; DLP status `masked_tasks_count`; Vault Transit integration test. Breaking: the socket needs `?ticket=`; the DLP status drops `masked_elements_count` / `redacted_strings_count`.
- **v1.4.2**: Open Source release and internationalization. Completed open-source governance compliance (Apache-2.0 License, Contributing Guidelines, Code of Conduct, Security Vulnerability Disclosure Policy, GitHub Issue & PR templates), hardened `.env.example`, English documentation suite, and alignment with OpenAI Codex for Open Source requirements.

---

## Documentation Index

| Document | Description |
| :--- | :--- |
| **[README.md](../README.md)** | Project introduction, AI Agent Safety pillars, architecture overview, and quick-start guide. |
| **[API.md](./API.md)** | Comprehensive API documentation for Auth, Tasks, Matrix, HITL Takeover, DLP, Federation, Scheduled Tasks, Session Vault, Video, Alerting, and Readiness endpoints. |
| **[ARCHITECTURE.md](./ARCHITECTURE.md)** | Deep architectural analysis covering Control Plane, Data Plane, Governance Layer, HITL reverse control channel, and multi-engine worker fleets. |
| **[CONFIGURATION.md](./CONFIGURATION.md)** | Environment variables reference, Docker Compose configurations, Kubernetes manifests, Helm values, and secrets management. |
| **[DATA_MODEL.md](./DATA_MODEL.md)** | SQLAlchemy database models, table schemas, migration scripts, and metadata specifications. |
| **[SECURITY_AND_POLICY.md](./SECURITY_AND_POLICY.md)** | Security threat modeling, RBAC permission matrix, Zero-Trust DLP masking, KMS envelope encryption, and network egress boundaries. |
| **[RUNBOOK.md](./RUNBOOK.md)** | SRE operations procedures, cluster failover guides, HITL intervention workflows, and disaster recovery. |
| **[USE_CASES.md](./USE_CASES.md)** | Enterprise case studies: CAPTCHA human takeover, cross-browser rendering matrices, credential protection, and multi-region disaster recovery. |
| **[OBSERVABILITY.md](./OBSERVABILITY.md)** | OpenTelemetry tracing, Prometheus metrics, structured JSON logging, alerting rules, and telemetry visualization. |
| **[IMPLEMENTATION_STATUS.md](./IMPLEMENTATION_STATUS.md)** | Feature tracking matrix, completed deliverables, and candidate evolutions after v1.5.1. |
| **[ROADMAP.md](./ROADMAP.md)** | Historical milestone evolution and future platform roadmap. |
| **[DEVELOPMENT.md](./DEVELOPMENT.md)** | Local development environment setup, mock backends, and test suite execution. |
| **[manual_test.md](./manual_test.md)** | End-to-end Operations Center manual test guide, checklist, and verification scripts. |
| **[TEST_REPORT.md](./TEST_REPORT.md)** | Verified test execution reports per release (test counts, the `browser_guard` core on three engines, the `tests/platform/` suite), real-browser runs, and Docker benchmarks. |
| **[superpowers/specs/2026-12-08-governed-session-core-design.md](./superpowers/specs/2026-12-08-governed-session-core-design.md)** | Design of the governed session core (`browser_guard`) and the platform migration (Phase 2). |
| **[superpowers/plans/2026-12-08-browser-guard-core.md](./superpowers/plans/2026-12-08-browser-guard-core.md)** | Implementation plan for Phase 1 (the standalone core library). |
| **[superpowers/plans/2026-12-08-platform-on-core.md](./superpowers/plans/2026-12-08-platform-on-core.md)** | Implementation plan for Phase 2 (v1.5.0: the platform on `browser_guard`). |
| **[superpowers/specs/2026-12-08-v1.5.1-hardening-design.md](./superpowers/specs/2026-12-08-v1.5.1-hardening-design.md)** | Design of v1.5.1 (stuck-task recovery, run fencing, live-stream tickets, action-level approval, plan actions). |

---

## Current Operational Boundaries & Notes

- **Enterprise Cloud Ingress & KMS**: While complete Kubernetes Kustomize manifests, Helm 3 charts, and ArgoCD blueprints are provided, enterprise cloud production deployments (AWS EKS, GCP GKE, Azure AKS) require pairing with organization-specific Ingress Controllers, TLS certificates, and production cloud KMS keys.
- **Deterministic Heuristics**: The selector self-healing engine uses deterministic DOM attribute similarity algorithms rather than asynchronous external vision LLMs, guaranteeing low-latency recovery, predictable behavior, and zero risk of external prompt injection.
- **HITL Takeover Channel**: The bidirectional reverse control channel supports click, text input, and key press injection. Advanced gestures (such as multi-point touch or drag-and-drop) are scheduled for subsequent iterations.
- **Multi-Cluster Federation**: Node heartbeats and the leader lease are held in the API process memory by `ClusterFederationManager` (optionally mirrored to the `cluster_nodes` table); there is no Redis lease. A leader whose heartbeat is older than `FEDERATION_LEASE_TTL_SECONDS` (default: 30s) is replaced on the next election check.
- **Worker crash**: since v1.5.1 the stuck-task reaper re-queues a task whose worker died, once its task lock has expired (up to `TASK_LOCK_TTL_SECONDS` + `STUCK_TASK_SWEEP_INTERVAL_SECONDS` after the crash; see `RUNBOOK.md`). A recovered task, like a retry after an infrastructure error, replays the plan from step 1; the browser action in flight when a worker lost its lock may already have completed on the target site.
- **Live-stream WebSocket**: since v1.5.1 `WS /v1/tasks/{id}/live-stream` requires a single-use ticket and passes an Origin check; behind a Host-rewriting proxy set `LIVE_STREAM_ALLOWED_ORIGINS`.
- **Cross-Browser Engine Binaries**: Ensure worker host environments or container images have all browser engines installed (`playwright install --with-deps chromium firefox webkit`).
