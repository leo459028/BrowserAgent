# Platform Roadmap & Milestone Evolution

The BrowserAgent roadmap evolves through verifiable, observable, and fully auditable architectural slices. Starting from v1.0, the primary operational console is hosted at `/operations`.

---

## Completed Milestones

### v0.1 – v0.6: Foundations of Governed Browser Automation
- Established asynchronous task lifecycle: `pending_approval` ➜ `queued` ➜ `executing` ➜ `completed` / `review` / `failed` (plus `blocked`, `aborted`).
- Implemented human-in-the-loop approval gates for high-risk browser workflows.
- Introduced token bucket rate limiting, idempotency key deduplication, and distributed worker task locking.
- Created immutable append-only audit logging and Dead Letter Queue (DLQ) task recovery.
- Established Planner and SkillHub schema contracts.

### v1.0: Operations Center & Enterprise Artifact Governance
- Launched the unified **Browser Agent Operations Center** web console (`/operations`).
- Added Operations Readiness diagnostics verifying DB, Kafka, S3, and worker status.
- Introduced S3/MinIO artifact storage backend with SHA-256 integrity hashing and tenant path containment.
- Implemented bulk DLQ replay and poisonous task quarantine isolation.
- Built backward-compatible Replay-Lite execution timelines.

### v1.1: Distributed Observability & Visual Step Replay
- End-to-end distributed tracing: W3C `traceparent` propagation, span lifecycle management, and circular in-memory TraceBuffer.
- Production Alerting Center: Real-time evaluation of 7 operational reliability rules with non-blocking webhook dispatching (Slack/Discord).
- Visual Step Replay: Step navigation tabs featuring DOM summaries, execution durations, and screenshot thumbnails.
- Docker Compose Production Readiness hardening validation and OIDC discovery.

### v1.2: Scheduled Tasks, Session Vault & Full Video Replay
- Scheduled Tasks Engine: Standard 5-field Cron evaluation, distributed Redis leasing locks, and anti-reentrancy concurrency policies (`skip`/`allow`).
- Session Vault: Playwright `storage_state` browser credential governance, automated cross-task injection, and one-click revocation.
- Full Video Recording: Continuous WebM screen video recording persisted to ArtifactStore with an embedded HTML5 player.
- OpenTelemetry OTLP Exporter: Asynchronous background Batch Span Exporter streaming traces to external APMs (Jaeger, Tempo, Datadog).
- Kubernetes Production Manifests: Complete Kustomize package (`deploy/k8s/`) and KEDA autoscaling blueprints.

### v1.3: Enterprise KMS Vault, Self-Healing & Live Telemetry
- Enterprise OIDC Authorization Code Flow SSO: PKCE verification, CSRF state protection, and secure HttpOnly `ba_session` cookies.
- Cryptographic KMS Envelope Encryption: AES-256-GCM envelope encryption supporting Local Keystore, AWS KMS, and HashiCorp Vault with tenant AAD binding.
- Heuristic Selector Self-Healing Cascade: 3-tier fallback recovery (semantic attributes, visible text similarity, DOM hierarchy) with `task.self_healed` auditing.
- Multi-Priority Queues: Dedicated traffic routing across `agent.tasks.high`, `queued`, and `batch` with worker pool isolation.
- Live Telemetry Broadcasting: Low-latency JPEG frame streaming over WebSockets (2 FPS) and online task cancellation (`POST /v1/tasks/{id}/abort`).
- Enterprise Helm 3 Chart (`deploy/helm/browser-agent/`) and GitOps ArgoCD continuous delivery blueprints.

### v1.4: Human-in-the-Loop Takeover, Multi-Engine Matrix & Zero-Trust DLP
- Bidirectional Remote Takeover (HITL): Execution pausing, reverse control channel for remote mouse clicks and keyboard typing, and human intervention audit accounting.
- Cross-Browser Matrix Execution Engine: Concurrent multi-engine dispatch across Chromium, Firefox, and WebKit with automated side-by-side comparison of execution times, verdicts, DOM self-healing, and rendering screenshots.
- Zero-Trust Dynamic DLP: Dynamic CSS Gaussian blur masking on sensitive DOM nodes, recursive regex scrubbing of Bearer tokens and API keys, and secret sanitization across all artifacts and metadata.
- Multi-Cluster Scheduling Federation: Distributed heartbeat leases, automatic leader re-election, split-brain protection, and forced failover re-election endpoints.

### v1.4.2: Open Source & Internationalization Release
- Complete Open Source compliance: Standard Apache-2.0 License, Contributing Guidelines, Contributor Covenant Code of Conduct, Security Vulnerability Policy, GitHub Issue & PR Templates.
- Hardened `.env.example` with comprehensive documentation and secure defaults.
- Complete English documentation suite aligned with OpenAI Codex for Open Source standards.

### v1.5.0-alpha.1 (pre-release): Governed Session Core Library (`browser_guard`, Phase 1)
- New import package `src/browser_guard/`: governance as a library with no infrastructure (no database, Redis, Kafka or Docker).
- One action gate, context-level guards that also hold for raw page navigation, live redacted event log, human control, session vault.
- Verified by `tests/core` on Chromium, Firefox and WebKit and by `examples/governed_session_demo.py`. The platform was unchanged in this phase.
- Local Docker Compose stack runs without MinIO (`ARTIFACT_BACKEND=local`); `docker-compose.s3.yml` adds MinIO from a digest-pinned Chainguard image because `minio/minio` no longer allows anonymous pulls.


### v1.5.0: Platform on the Governed Session Core (Phase 2)
- The worker executes every task through a `browser_guard.GovernedSession`; platform adapters live in `src/browser_agent/execution/` (event sink, artifact store, vault store, control channel, live hub, plan steps). The old `services/browser.py`, `services/self_healing.py` and `services/live_telemetry.py` were removed.
- Step rows are written as events arrive, with measured `duration_ms` and `attempt`; each step links only its own screenshot; every core event is audited as `guard.<event type>`.
- Deterministic failures (selector not found, navigation blocked, policy denial, invalid caller plan, vault error) end the task `failed` with no retry and no DLQ; abort and pause timeout end it `aborted`; infrastructure errors keep retry and DLQ. The worker renews its task lock while a task runs.
- Redis control channel (`ba:control:{task_id}`) and live hub (`ba:live:{task_id}`, `ba:live:latest:{task_id}`): pause, takeover, abort and live view work with API and worker in separate containers; control routes return `503` when Redis is unreachable.
- Caller-supplied plans in `metadata.plan` are validated at submission (`422`) and executed without fallback; `goto` URLs must pass the allowlist (`plan url not allowlisted`).
- Allowlist semantics aligned with the core: empty denies all, `*` allows all, subdomains of a listed domain pass; `/readyz` and `/v1/ops/readiness` report `checks.allowlist` and `checks.kms`.
- KMS providers fail closed (`KmsError`, no mock keys); real Vault Transit driver; plaintext sessions rejected; undecryptable sessions listed as `invalid`; trace artifacts restricted to operator/admin.
- Plan: [superpowers/plans/2026-12-08-platform-on-core.md](./superpowers/plans/2026-12-08-platform-on-core.md).

#### Breaking changes in v1.5.0
- An empty `ALLOWLIST_DOMAINS` now blocks every navigation and every task domain; use `*` to allow all hosts explicitly.
- Vault sessions created under `KMS_PROVIDER=vault`, under `aws` while AWS was unreachable, under a local key that is not exactly 32 bytes, or stored unencrypted must be re-created (they now fail to decrypt and are listed as `status: "invalid"`).
- A failed step now fails the task (`failed`, no retry, no DLQ).
- Steps no longer share one screenshot: each step links only the screenshot its own action produced.

### v1.5.1 (Current): Hardening
- **Stuck-task recovery**: the worker loop sweeps on idle polls (`services/recovery.py`); an `executing` task whose task lock expired and which is unchanged for `STUCK_TASK_GRACE_SECONDS` returns to `queued` (`task.recovered`, `reliability.recovered_count`), up to `MAX_TASK_RETRIES` times, then the DLQ (`WorkerLost`); stale `queued` tasks are republished; **Recover Stuck Tasks** / `POST /v1/ops/tasks/recover-stuck`; metric `browser_agent_tasks_recovered_total{outcome}`.
- **Run ownership**: unique task-lock owner per worker process, `reliability.run_id` fencing of every write of a run, abort on lock loss (`lock_lost`), `task.stale_run_discarded`.
- **Live-stream authentication**: single-use tickets (`POST /v1/tasks/{id}/live-stream/ticket`, 30 s), Origin check (`LIVE_STREAM_ALLOWED_ORIGINS`), close code `4401` and `task.live_stream_denied`, ticket redaction in uvicorn logs, tenant check on `live-frame`.
- **Action-level approval**: plan step flag `require_approval` and `SELF_HEALING_ON_HEAL=require_approval`; `GET/POST /v1/tasks/{id}/action-approval[/{request_id}]` (first decision wins, `409` otherwise); **Action Approval** panel with **Approve Action** / **Deny Action**, countdown and note; `Approval:` line in Visual Step Replay; abort during the wait ends the task `aborted`.
- **Plan actions and flags**: `select`, `wait_for` (optional `timeout_ms`), `secret` on `fill` / `select`.
- **Last-step checkpoint**: a pause or abort sent during the last step is applied before the run ends.
- **DLP status**: `masked_tasks_count` from the database replaces the undriven counters.
- **Vault Transit integration test** against a real Vault dev server (`docker-compose.vault.yml`).
- Design: [superpowers/specs/2026-12-08-v1.5.1-hardening-design.md](./superpowers/specs/2026-12-08-v1.5.1-hardening-design.md). No database migration.

#### Breaking changes in v1.5.1
- `WS /v1/tasks/{id}/live-stream` requires `?ticket=` from `POST /v1/tasks/{id}/live-stream/ticket`; without it the socket closes with `4401`. Behind a Host-rewriting proxy set `LIVE_STREAM_ALLOWED_ORIGINS`.
- `GET /v1/ops/dlp/status` no longer returns `masked_elements_count` and `redacted_strings_count`; it returns `masked_tasks_count`.

---

## Future Candidate Roadmap (after v1.5.1)

- **Delivered in v1.5.1** (candidates after v1.5.0): plan actions `select` and `wait_for`, action-level approval in the UI, re-queueing of tasks stuck in `executing`, authentication of the live-stream WebSocket.
- **Remaining candidates**: CDP screencast for the live view; transactional outbox for queue publishing; WebRTC remote desktop (below).
- **Interactive Remote Desktop WebRTC Console**: Transition from JPEG WebSocket frame streaming to ultra-low-latency bidirectional WebRTC media streams with multi-cursor collaborative drag-and-drop.
- **Adaptive Jittered Backoff & Circuit Breaker**: Dynamic traffic-aware retry policies with automatic circuit breaking for degraded downstream websites.
- **Locally Deployed Small VLM Agent Assistance**: Optional integration of local open-weights vision language models (e.g., Llama-Vision-11B or Qwen2-VL) executed strictly on-premises for complex spatial visual reasoning.
- **Zero-Trust Device Fingerprinting**: Hardware security token authentication and dynamic context-aware policy enforcement for high-risk browser sessions.
