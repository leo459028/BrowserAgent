# Implementation Status Matrix

*Last Updated: 2026-12-08 (v1.5.0: the platform runs on the `browser_guard` core, Phases 1 and 2 delivered)*

---

## Executive Summary

The repository has delivered **v1.5.0: the platform on the governed session core**. The worker executes every task through `browser_guard.GovernedSession`, so allowlist, DLP, human control, self-healing and the Session Vault run through one audited gate in both the library and the platform. See the [Phase 2 plan](./superpowers/plans/2026-12-08-platform-on-core.md).

v1.4.2 delivered **Bidirectional Remote Takeover (HITL), Cross-Browser Matrix Execution (Chromium/Firefox/WebKit), Zero-Trust Dynamic DLP, Multi-Cluster Federation & Operations Center v1.4.2**. Building upon the robust foundation of v1.3 (OIDC SSO, Session KMS Vault, Selector Self-Healing, Priority Queues, Live Stream, Helm Chart), this release solidifies:
1. **Bidirectional Remote Takeover (Human-in-the-Loop)**: Low-latency reverse control channel, interactive pause/resume, mouse click and keyboard input injection, and full intervention audit accounting.
2. **Cross-Browser Matrix Execution Engine**: Concurrent multi-engine dispatch across Chromium, Firefox, and WebKit with automated side-by-side comparison of execution times, verdicts, DOM self-healing, and rendering screenshots.
3. **Zero-Trust Dynamic DLP**: Real-time CSS Gaussian blur masking on sensitive DOM nodes, recursive regex scrubbing of Bearer tokens and API keys, and secret sanitization across all artifacts and metadata.
4. **Multi-Cluster Scheduling Federation**: Distributed heartbeat leases, automatic leader re-election, split-brain protection, and forced failover re-election endpoints.
5. **Open Source & Internationalization Governance**: Standard Apache-2.0 License, Contributing Guidelines, Contributor Covenant Code of Conduct, Security Vulnerability Policy, GitHub Issue/PR Templates, and full English documentation suite.

---

## Completed Capabilities

- [x] **Operations Center Web Console (`GET /operations`)**: Upgraded to v1.4.2 with DLP status badges, Federation node badges, browser engine selectors, one-click matrix execution, interactive HITL control toolbar (Pause / Resume / Key Input / Canvas Click), cross-browser comparison panels, and federation topology visualizers.
- [x] **HITL Remote Takeover Control Channel (`POST /v1/tasks/{id}/{pause,interact,resume}`)**: Suspends autonomous loops, receives reverse mouse clicks and keyboard keystrokes, injects commands directly into live Playwright frames, and records intervention timestamps with `task.human_intervened = True`.
- [x] **Cross-Browser Matrix Engine (`POST /v1/tasks/matrix`, `GET /v1/tasks/matrix/{matrix_id}`)**: Dispatches uniform tasks concurrently across Chromium, Firefox, and WebKit; aggregates results and displays comparison matrices.
- [x] **Platform on `browser_guard` (v1.5.0, Phase 2; `src/browser_agent/runner.py`, `src/browser_agent/execution/`)**: `TaskRunner` builds a `SessionConfig` per task (allowlist, DLP mask and redactor, `HeuristicLocatorResolver(SELF_HEALING_THRESHOLD)`, Session Vault, control channel, frame sink) and runs the plan through `GovernedSession` on Chromium, Firefox or WebKit. `SqlAlchemyEventSink` writes step rows live (`attempt`, `duration_ms`, own screenshot only) and audits every event as `guard.*`. Deterministic failures end the task `failed` (no retry, no DLQ); abort and pause timeout end it `aborted`. Replaces the removed `services/browser.py`, `services/self_healing.py` and `services/live_telemetry.py`.
- [x] **Cross-process control and live view (v1.5.0)**: `RedisControlChannel` (`ba:control:{task_id}`) and `RedisLiveHub` (`ba:live:{task_id}`, `ba:live:latest:{task_id}`) selected by `RELIABILITY_STORE=redis`; control routes return `503` when Redis is unreachable.
- [x] **Caller-supplied plans (v1.5.0)**: `metadata.plan` validated at submission (`422`), `goto` URLs checked against the allowlist, executed with no planner fallback (`metadata.planner.source = "caller"`).
- [x] **Readiness configuration checks (v1.5.0)**: `/readyz` and `/v1/ops/readiness` report `checks.allowlist` and `checks.kms`; status `degraded` with warnings.
- [x] **Zero-Trust Dynamic DLP Service (`src/browser_agent/services/dlp.py`, `GET /v1/ops/dlp/status`)**: Injects `filter: blur(8px)` onto password input fields; scrubs high-entropy tokens (Bearer, JWT, OpenAI, AWS) from metadata, logs, and artifacts.
- [x] **Multi-Cluster Federation Manager (`src/browser_agent/services/federation.py`, `GET/POST /v1/ops/federation/*`)**: Distributed heartbeat leasing, automatic leader promotion on heartbeat timeout, split-brain protection, and administrative leadership re-election.
- [x] **Database Schema Migrations (`alembic/versions/0004_v14_federation_and_matrix.py`)**: Created `cluster_nodes` table; extended `tasks` table with `browser_engine`, `matrix_id`, `human_intervened`, and `dlp_masked`.
- [x] **Enterprise Helm 3 Chart (`deploy/helm/browser-agent/`)**: Version 1.5.0 chart with complete templates and production values covering DLP, federation, matrix runners, and KEDA autoscaling.
- [x] **Enterprise OIDC Authorization Code Flow SSO (`GET /v1/auth/oidc/login`, `GET /v1/auth/oidc/callback`)**: PKCE code verifier/challenge generation, CSRF state verification, JWT claim validation, and secure HttpOnly `ba_session` cookie governance.
- [x] **KMS Cryptographic Session Vault (`src/browser_agent/crypto/kms.py`)**: AES-256-GCM envelope encryption supporting Local Keystore (exactly 32-byte key), AWS KMS, and HashiCorp Vault Transit drivers with tenant AAD binding. Since v1.5.0 every provider fails closed (`KmsError`, no fallback keys) and plaintext sessions are rejected.
- [x] **KMS Cryptographic Verification Endpoints (`GET /v1/ops/kms/status`, `POST /v1/sessions/{name}/validate`)**: Data-key round trip reported as `active` or `unavailable` (never a 500), session integrity validation; `GET /v1/sessions` marks undecryptable sessions `invalid`.
- [x] **Deterministic Selector Self-Healing (`browser_guard.HeuristicLocatorResolver`)**: 3-tier fallback cascade (semantic attributes, visible text similarity, DOM hierarchy) with similarity scoring (threshold `SELF_HEALING_THRESHOLD`, default 0.65) and `task.self_healed` audit logging.
- [x] **Multi-Priority Kafka Queues (`high`, `queued`, `batch`)**: Priority-based topic routing, dedicated worker pool subscriptions, and queue depth telemetry (`GET /v1/ops/queues`).
- [x] **WebSocket Live Frame Streaming (`WS /v1/tasks/{id}/live-stream`)**: JPEG frames published after every action and once per second while paused, and online task cancellation (`POST /v1/tasks/{id}/abort`). The WebSocket is not authenticated (open item).
- [x] **Scheduled Tasks Engine (`/v1/scheduled-tasks`)**: 5-field Cron parser, distributed Redis leasing locks (TTL 55s), anti-reentrancy concurrency policies (`skip`/`allow`), and manual trigger support. Since v1.5.0 a `task_template.metadata.plan` is validated on create and update (`422`).
- [x] **Full-Motion WebM Video Recording (`GET /v1/tasks/{id}/video`)**: Automated Playwright screen recording persisted to ArtifactStore and integrated into the Operations Center video player.
- [x] **OpenTelemetry OTLP Batch Span Exporter (`GET/POST /v1/ops/otlp/*`)**: Background asynchronous worker streaming spans via OTLP HTTP/JSON to external APMs (Jaeger, Datadog).
- [x] **Production Alerting Center (`GET /v1/ops/alerts`, `POST /v1/ops/alerts/test-dispatch`)**: Real-time evaluation of 7 operational reliability rules with non-blocking webhook dispatching.
- [x] **Distributed Tracing Inspector (`GET /v1/ops/traces/{trace_id}`)**: Hierarchical span tree visualization with W3C `traceparent` context propagation.
- [x] **Visual Step Replay (`GET /v1/tasks/{id}/replay`)**: Step navigation tabs with DOM summaries, execution durations, thumbnail links, and backward-compatible timelines.
- [x] **Dead Letter Queue (DLQ) Governance**: Single replay, bulk replay, and poisonous task quarantine isolation.
- [x] **Governed Session Core Library (`src/browser_guard/`, Phase 1)**: Infrastructure-free `GovernedSession` with a single action gate (control, budget, policy, approval, execute, record), context-level navigation allowlist (redirect hops and popups included) and DLP init-script mask, live redacted event log (in-memory / JSON Lines), `RulePolicy`, approval gates, redacted untrusted observations, in-process control channel with human takeover and live frames, heuristic locator resolver with policy re-evaluation, AES-256-GCM session vault with exact 32-byte local key, optional OpenTelemetry spans, and `examples/governed_session_demo.py`. Since v1.5.0 the platform runs on it.
- [x] **Automated Verification Suite**: **336 tests across 59 modules** (including 126 core tests on Chromium, Firefox and WebKit and 107 `tests/platform/` tests; 10 Redis tests skip without `TEST_REDIS_URL`) covering unit tests, cryptographic round-trips, integration flows, and real Playwright browser E2E runs.

---

## Future Candidate Roadmap (after v1.5.0)

- **Open items from v1.5.0**: re-queueing tasks stuck in `executing` after a worker crash, authentication of the live-stream WebSocket, new plan actions (`select`, `wait` for a selector), action-level approval in the UI, CDP screencast. Known limits: the Vault provider is tested against a stubbed transport only; `masked_elements_count` in `GET /v1/ops/dlp/status` is not driven by task execution.

- **WebRTC Interactive Remote Desktop**: Transition from JPEG WebSocket frame streaming to ultra-low-latency WebRTC media streams with multi-cursor collaborative drag-and-drop.
- **Adaptive Jittered Backoff & Circuit Breaker**: Dynamic traffic-aware retry policies with automatic circuit breaking for degraded downstream websites.
- **Locally Deployed Small VLM Agent Assistance**: Optional integration of local open-weights vision language models (e.g., Llama-Vision-11B or Qwen2-VL) executed strictly on-premises for complex spatial visual reasoning.
- **Zero-Trust Device Fingerprinting**: Hardware security token authentication and dynamic context-aware policy enforcement for high-risk browser sessions.
