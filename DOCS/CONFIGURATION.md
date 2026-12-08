# Configuration Guide

Configuration settings in BrowserAgent are managed through Pydantic BaseSettings in [src/browser_agent/config.py](../src/browser_agent/config.py). Settings can be injected via `.env` files, shell environment variables, or container orchestrators (Docker Compose, Kubernetes ConfigMaps/Secrets).

---

## Environment Variables Reference

| Variable | Default / Example | Description |
| :--- | :--- | :--- |
| `APP_NAME` | `browser-agent` | Application name displayed in OpenAPI documentation and headers. |
| `APP_VERSION` | `1.5.1` | Semantic release version. |
| `APP_ENV` | `local` | Deployment environment identifier (`local`, `staging`, `production`). |
| `APP_LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `APP_SECRET_KEY` | `change-me` | Secret key used to sign local development HS256 tokens. Must be modified in production. |
| `DEFAULT_BROWSER_ENGINE` | `chromium` | Default Playwright execution engine (`chromium`, `firefox`, `webkit`). |
| `DLP_ENABLED` | `true` | Enables Zero-Trust Dynamic Data Loss Prevention (DLP). |
| `DLP_MASK_PASSWORDS` | `true` | With `DLP_ENABLED`, the worker passes `DEFAULT_MASK_SELECTORS` to the session: a context init script blurs (`filter: blur(8px)`) password inputs and the other masked selectors before first paint. |
| `DLP_REDACT_TOKENS` | `true` | With `DLP_ENABLED`, enables the session `Redactor`: Bearer tokens, API keys and secrets are redacted from every event and `guard.*` audit payload. |
| `FEDERATION_ENABLED` | `true` | Enables multi-cluster scheduling federation and disaster recovery failover. |
| `FEDERATION_NODE_ID` | `node-local-1` | Unique node identifier in the multi-cluster federation topology. |
| `FEDERATION_REGION` | `local-dev` | Geographic or cloud region identifier for the node (e.g., `us-east-1`). |
| `FEDERATION_HEARTBEAT_INTERVAL_SECONDS` | `10` | Heartbeat interval (seconds) for federation nodes. |
| `FEDERATION_LEASE_TTL_SECONDS` | `30` | A leader whose last heartbeat is older than this is replaced on the next election check. The lease is held in the API process memory by `ClusterFederationManager` (no Redis lease). |
| `REMOTE_TAKEOVER_ENABLED` | `true` | When true the worker gives each session the control channel (pause / resume / abort / human actions). With `false`, the control routes still queue commands but no session reads them. |
| `REMOTE_TAKEOVER_TIMEOUT_SECONDS` | `300` | A pause that is not resumed within this many seconds **aborts** the task (`aborted`). |
| `AUTH_ENABLED` | `true` | Enforces authentication and RBAC checks across protected endpoints. |
| `AUTH_MODE` | `local` | Authentication mode: `local` (HS256 tokens) or `jwks` (RS256 IdP verification). |
| `AUTH_JWKS_URL` | `https://idp.example/jwks.json` | JWKS endpoint URL for fetching RS256 public keys. |
| `AUTH_OIDC_ISSUER_URL` | `https://idp.example` | OIDC issuer URL for dynamic discovery when `AUTH_JWKS_URL` is omitted. |
| `AUTH_JWKS_CACHE_TTL_SECONDS` | `300` | In-memory cache duration (seconds) for fetched JWKS keysets. |
| `AUTH_JWKS_REQUEST_TIMEOUT_SECONDS` | `5` | Network timeout (seconds) for fetching JWKS keysets. |
| `AUTH_LOCAL_TOKENS_ENABLED` | `true` | Enables the `/v1/auth/local-token` endpoint (must be `false` in production). |
| `AUTH_JWT_ISSUER` | `browser-agent-local` | Expected JWT issuer (`iss` claim). |
| `AUTH_JWT_AUDIENCE` | `browser-agent-api` | Expected JWT audience (`aud` claim). |
| `AUTH_OIDC_CLIENT_ID` | `browser-agent-client` | Client ID for Enterprise OIDC Authorization Code Flow. |
| `AUTH_OIDC_CLIENT_SECRET` | `secret` | Client Secret for Enterprise OIDC Authorization Code Flow. |
| `AUTH_OIDC_REDIRECT_URI` | `http://localhost:8000/v1/auth/oidc/callback` | Callback redirect URI registered with the identity provider. |
| `KMS_PROVIDER` | `local` | Key Management Service provider driver (`local`, `aws`, `vault`). Every provider fails closed: no fallback keys; any failure raises `KmsError`. Check with `GET /v1/ops/kms/status`. |
| `KMS_KEY_ID` | `local-kek-v1` | Key identifier for the Key Encryption Key (KEK). |
| `KMS_MASTER_KEY` | `01234567890123456789012345678901` | Local AES-256-GCM key-encryption key. Must be **exactly 32 bytes** (UTF-8): any other length raises `KmsError` (no padding or truncation), `/readyz` reports `checks.kms.ready: false` and status `degraded`. The vault is built only for tasks with `use_session` or `save_session_as`, so a wrong key fails those tasks (retried, then DLQ) and leaves other tasks running. |
| `KMS_REGION` | `us-east-1` | AWS region when using `KMS_PROVIDER=aws`. |
| `VAULT_ADDR` | `http://localhost:8200` | HashiCorp Vault server address when using `KMS_PROVIDER=vault`. Since v1.5.0 it is used for real: `POST {VAULT_ADDR}/v1/transit/datakey/plaintext/{KMS_KEY_ID}` and `POST {VAULT_ADDR}/v1/transit/decrypt/{KMS_KEY_ID}` (5 s timeout). |
| `VAULT_TOKEN` | (empty) | Vault token sent as `X-Vault-Token`. Empty means every Vault KMS call raises `KmsError`. |
| `MULTI_PRIORITY_ENABLED` | `true` | Enables priority topic partitioning (`agent.tasks.high`, `queued`, `batch`). |
| `QUEUE_HIGH_TOPIC` | `agent.tasks.high` | High-priority task Kafka topic. |
| `QUEUE_DEFAULT_TOPIC` | `agent.tasks.queued` | Standard-priority task Kafka topic. |
| `QUEUE_BATCH_TOPIC` | `agent.tasks.batch` | Low-priority batch task Kafka topic. |
| `WORKER_POOL` | `default` | Worker pool identifier for topic subscription isolation. |
| `LIVE_BROADCAST_ENABLED` | `true` | When true the worker gives each session the live hub as frame sink (one JPEG frame per action, one per second while paused). |
| `SELF_HEALING_ENABLED` | `true` | Enables heuristic multi-attribute selector self-healing cascade. |
| `SELF_HEALING_THRESHOLD` | `0.65` | Similarity a healed selector must reach. Read by the worker since v1.5.0: `HeuristicLocatorResolver(SELF_HEALING_THRESHOLD)`. |
| `SELF_HEALING_ON_HEAL` | `allow` | (v1.5.1) What an action on a healed target needs: `allow` (runs), `require_approval` (waits for **Approve Action** / **Deny Action**, as a `require_approval` plan step does) or `deny` (the step fails with `PolicyDenied`). Passed to `SessionConfig.on_heal`; any other value fails at startup. |
| `ACTION_APPROVAL_TIMEOUT_SECONDS` | `300` | (v1.5.1) How long an action flagged for approval waits for a decision; when it runs out the task ends `failed` (`ApprovalTimeout`). Must be > 0 (the settings refuse 0 or a negative value at startup). |
| `LIVE_STREAM_TICKET_TTL_SECONDS` | `30` | (v1.5.1) Lifetime of the single-use ticket from `POST /v1/tasks/{id}/live-stream/ticket` (`expires_in` in the response). Must be > 0 (the settings refuse 0 or a negative value at startup). |
| `LIVE_STREAM_ALLOWED_ORIGINS` | (empty) | (v1.5.1) Comma list of browser origins (`scheme://host[:port]`, e.g. `https://ops.example.com`) allowed to open the live-stream WebSocket. Empty means the origin's `host[:port]` must equal the request's `Host` header. **Behind a reverse proxy or ingress that rewrites `Host`** (for example to the upstream service name) the same-host rule refuses the Operations Center's own socket (close code `4401`, audit `task.live_stream_denied` with `reason: origin`): list the public origin(s) here, or make the proxy preserve `Host`. A missing `Origin` (a non-browser client) is allowed; the ticket is still required. |
| `DATABASE_URL` | `postgresql+psycopg://agent:agent@postgres:5432/agent` | PostgreSQL database connection string. |
| `REDIS_URL` | `redis://redis:6379/0` | Redis instance connection string. |
| `RELIABILITY_STORE` | `memory` (code default; `redis` in `.env.example` and Compose) | Reliability backend store (`redis` or `memory`). Also selects the control channel, live hub, live-stream ticket store and approval broker: `redis` uses `ba:control:{task_id}`, `ba:live:{task_id}`, `ba:ws-ticket:{ticket}` and `ba:approval:*` so API and worker can run in separate containers; `memory` works only when both run in one process (the stuck-task reaper included: with `memory` its task locks are per process). |
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka:9092` | Kafka broker bootstrap list. |
| `DLQ_TOPIC` | `agent.tasks.dlq` | Dead Letter Queue topic for permanently failed tasks. |
| `ARTIFACT_BACKEND` | `local` | Artifact storage driver (`local` or `s3`). The local Compose stack uses `local` (shared `artifacts` volume); `docker-compose.s3.yml` and the production Compose file use `s3`. |
| `ARTIFACT_BASE_PATH` | `/data/artifacts` | Filesystem root path when using local artifact storage. |
| `MINIO_ENDPOINT` | `minio:9000` | S3-compatible object storage endpoint. |
| `MINIO_ACCESS_KEY` | `minio` | S3 storage access key ID. |
| `MINIO_SECRET_KEY` | `minio12345` | S3 storage secret access key. |
| `MINIO_BUCKET` | `browser-agent` | S3 bucket name for task artifacts and session vaults. |
| `ALLOWLIST_DOMAINS` | `example.com,example.org` | Comma-separated navigation allowlist (exact host or any subdomain, case-insensitive). **Empty denies everything** (`/readyz` reports `degraded`); `*` allows all hosts explicitly. Applied at task creation (`metadata.domains`, plan `goto` URLs) and by the session to every navigation. |
| `TASK_CREATE_RATE_LIMIT_PER_MINUTE` | `60` | Client rate limit per minute for task submissions. |
| `TASK_LOCK_TTL_SECONDS` | `300` | Distributed lock lease duration for executing workers; a heartbeat thread renews it while a task runs. |
| `MAX_TASK_RETRIES` | `2` | Attempts for infrastructure errors before routing a task to the DLQ. Deterministic step failures are never retried. Since v1.5.1 also the number of times the stuck-task reaper re-queues a task whose worker died; after that the task goes to the DLQ (`WorkerLost`). |
| `STUCK_TASK_GRACE_SECONDS` | `60` | (v1.5.1) The reaper recovers an `executing` task only when it has been unchanged this long **and** its task lock is free (the lock expires `TASK_LOCK_TTL_SECONDS` after the worker's heartbeat stops). |
| `STUCK_QUEUED_SECONDS` | `900` | (v1.5.1) A `queued` task unchanged this long (or whose queue publish failed) with a free lock is republished, at most once per this window. |
| `STUCK_TASK_SWEEP_INTERVAL_SECONDS` | `30` | (v1.5.1) Seconds between reaper sweeps. A sweep runs in the worker loop when a Kafka poll returns no message; the reliability-store lock `reaper:sweep` (TTL = the interval) lets one worker sweep per interval. |
| `WORKER_MAX_POLL_INTERVAL_SECONDS` | `1800` | Kafka consumer `max_poll_interval_ms` (in seconds) so a long task, including a paused takeover, does not trigger a consumer-group rebalance. |
| `TASK_TIMEOUT_SECONDS` | `120` | Per-action timeout in seconds (`SessionConfig.action_timeout_seconds`). With self-healing on, a missing target is probed for at most 3 s before the resolver runs. |
| `BROWSER_HEADLESS` | `true` | Launches Playwright in headless mode. |
| `WORKER_SERVICE_ID` | `worker-local` | Worker identity recorded in execution audit logs. |
| `WORKER_RECORD_VIDEO_DEFAULT` | `true` | Automatically records WebM full-session video for every task run. |
| `SCHEDULER_ENABLED` | `true` | Enables background Cron schedule evaluation. |
| `ALERT_WEBHOOK_URL` | `https://hooks.slack.com/...` | Slack/Discord webhook URL for production alert notifications. |
| `ALERT_DLQ_THRESHOLD` | `5` | DLQ backlog threshold triggering Warning alert. |
| `ALERT_AUTH_FAILURES_THRESHOLD` | `10` | Authentication failures threshold triggering Warning alert. |
| `ALERT_QUARANTINE_THRESHOLD` | `3` | Quarantined tasks threshold triggering Warning alert. |
| `ALERT_WEBHOOK_TIMEOUT_SECONDS` | `3.0` | Network timeout for outbound webhook dispatches. |
| `OTEL_ENABLED` | `false` | Enables OpenTelemetry OTLP batch span streaming. |
| `OTEL_SERVICE_NAME` | `browser-agent` | Service name attached to exported spans and traces. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318/v1/traces` | OTLP HTTP/JSON receiver endpoint. |
| `OTEL_RESOURCE_ATTRIBUTES` | `service.namespace=browser-agent` | Standard OpenTelemetry resource attribute key-value pairs. |
| `OTEL_PROPAGATORS` | `tracecontext,baggage` | W3C context propagation headers. |

---

## Enterprise Helm 3 Deployment (`deploy/helm/browser-agent/`)

BrowserAgent provides production-ready Helm 3 chart templates under `deploy/helm/browser-agent/`:

```text
deploy/helm/browser-agent/
├── Chart.yaml                  # Chart definition (version 1.5.1)
├── values.yaml                 # Production default configurations
└── templates/
    ├── NOTES.txt               # Post-installation instructions
    ├── _helpers.tpl            # Template helper macros
    ├── configmap.yaml          # Global environment variables
    ├── secret.yaml             # Encrypted secrets and KMS configurations
    ├── api-deployment.yaml     # FastAPI Control Plane deployment
    ├── api-service.yaml        # Control plane ClusterIP service
    ├── worker-deployment.yaml  # Playwright Worker fleet deployment
    ├── ingress.yaml            # Ingress routing rules
    └── keda-scaledobject.yaml  # KEDA Kafka Lag horizontal autoscaler
```

The v1.5.1 settings are chart values under `config` (rendered into the ConfigMap): `liveStreamTicketTtlSeconds` (30), `liveStreamAllowedOrigins` (`""`), `selfHealingOnHeal` (`allow`), `actionApprovalTimeoutSeconds` (300), `stuckTaskGraceSeconds` (60), `stuckQueuedSeconds` (900), `stuckTaskSweepIntervalSeconds` (30). Set `liveStreamAllowedOrigins` to the ingress origin (e.g. `https://agent.internal.example.com`) when the ingress does not pass the original `Host` to the API. The Kustomize `deploy/k8s/configmap.yaml` and `.env.production.example` carry the same seven variables with the same defaults.

### Validating Helm Templates:
```bash
helm lint deploy/helm/browser-agent
helm template browser-agent deploy/helm/browser-agent
```

### GitOps ArgoCD Blueprint:
A declarative continuous delivery application manifest is provided at `deploy/gitops/argocd-application.yaml`, supporting automated drift detection, pruning, and self-healing.

---

## Kubernetes Kustomize Manifests (`deploy/k8s/`)

For environments using raw Kubernetes manifests, a complete Kustomize package is available:

```text
deploy/k8s/
├── kustomization.yaml
├── configmap.yaml
├── secret.example.yaml
├── service.yaml
├── api-deployment.yaml
├── worker-deployment.yaml
├── ingress.yaml
└── keda-worker-scaledobject.yaml
```

Inspect rendered manifests:
```bash
kubectl kustomize deploy/k8s/
```

---

## Production-Like Compose Verification

To inspect hardened production Compose configurations:

```bash
docker compose --env-file .env.production.example -f docker-compose.prod.yml config
```

To run the local stack with the S3 artifact backend (MinIO) instead of local volume storage:

```bash
docker compose -f docker-compose.yml -f docker-compose.s3.yml up -d --build
```

Baseline production hardening checks:
- `APP_ENV=production`
- `AUTH_MODE=jwks` with `AUTH_LOCAL_TOKENS_ENABLED=false`
- `RELIABILITY_STORE=redis`
- `ARTIFACT_BACKEND=s3`
- `SCHEDULER_ENABLED=true`
- `DLP_ENABLED=true`
- `REMOTE_TAKEOVER_ENABLED=true`

---

## Docker Compose Services

| Service | Port | Architectural Role |
| :--- | :--- | :--- |
| `api` | 8000 | FastAPI Control Plane & Operations Center web console |
| `worker` | Internal | Kafka consumer + Playwright multi-engine runner |
| `postgres` | 5432 | Relational database (Tasks, Schedules, Audit Logs) |
| `redis` | 6379 | Reliability store, rate limiter, distributed locks, control channel (`ba:control:*`) and live hub (`ba:live:*`). Compose maps it to host port `16379` for host-side Redis tests. |
| `kafka` | 9092 | Distributed task event bus (`high`, `queued`, `batch`, `dlq`) |
| `minio` | 9000, 9001 | S3-compatible artifact storage backend. Not in the default stack: added by `docker-compose.s3.yml` (local) and present in `docker-compose.prod.yml`. Image: Chainguard's MinIO build pinned by digest, because `minio/minio` and `quay.io/minio/minio` no longer allow anonymous pulls. |

---

## `browser_guard` SessionConfig

The core library reads **no environment variables**; everything is passed to `browser_guard.session.SessionConfig`.

| Field | Default | Meaning |
| :--- | :--- | :--- |
| `allow_domains` | required | Allowed navigation hosts (exact or subdomain). `[]` denies all, `["*"]` allows all. A plain string is rejected. |
| `policy` | `RulePolicy()` (allow all actions) | Any object with `async evaluate(request, state) -> Decision`. |
| `browser` | `LocalBrowserProvider("chromium")` | `LocalBrowserProvider(engine, headless)` or `RemoteBrowserProvider(ws_endpoint=...)` or `RemoteBrowserProvider(cdp_endpoint=...)`. |
| `event_sink` | `InMemoryEventSink()` | `JsonlEventSink(path)` or any `async emit(event)`. |
| `artifact_store` | `None` → `LocalArtifactStore` in a new temp directory | Where screenshots, HTML, video and traces go. |
| `approval_gate` | `DenyApprovalGate()` | `CallbackApprovalGate(fn)` or any `async request(...) -> ApprovalOutcome`. |
| `approval_timeout_seconds` | `300.0` | Timeout is a denial (`ApprovalTimeout`). |
| `redactor` | `Redactor()` | Regex rules applied to every event payload, text and observation. |
| `subresources` | `"any"` | `"allowlist"` also checks non-navigation requests. |
| `mask_selectors` | the six selectors of the platform's DLP mask | CSS selectors blurred before first paint; their field values are treated as secrets. |
| `record_video` / `record_trace` | `False` / `False` | Trace artifacts are always `unredacted: true`. |
| `max_actions` / `max_duration_seconds` | `None` / `None` | Budgets; exceeding ends the session's ability to act. |
| `action_timeout_seconds` | `30.0` | Playwright timeout per action and target wait. |
| `audit_failure` | `"block"` | `"warn"` logs and continues when the sink fails. |
| `storage_state` | `None` | Playwright storage state for the context. |
| `viewport` | `(1440, 900)` | Context viewport (and video size). |
| `labels` | `{}` | Copied onto every event. |
| `session_id` | `None` → random hex | Session identifier. |
| `control` / `frame_sink` | `None` / `None` | `InProcessControlChannel()` for pause / resume / abort / human actions; any `FrameSink` for JPEG live frames. |
| `pause_timeout_seconds` | `300.0` | A pause that lasts longer aborts the session. |
| `resolver` / `on_heal` | `None` / `"allow"` | `HeuristicLocatorResolver(0.65)`; `on_heal` `"require_approval"` or `"deny"` tightens healed actions. |
| `vault` / `use_session` | `None` / `None` | `SessionVault(store, LocalKmsProvider(key32), scope)`; `use_session` loads a saved state at open (requires `vault`). |

### Packaging extras

- Base install (`pip install .`): `playwright>=1.49,<2` and `cryptography`, enough for `browser_guard`.
- `pip install .[server]`: every other runtime dependency of the platform (FastAPI, SQLAlchemy, Redis, Kafka, boto3, ...). `requirements.txt` still installs everything, including test tools.
- `pip install .[otel]`: `opentelemetry-api`, which turns on one span per core action.
