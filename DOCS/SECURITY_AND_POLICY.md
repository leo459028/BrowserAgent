# Security, AI Safety & Governance Policies

This document specifies the security boundaries, AI agent safety guardrails, Role-Based Access Control (RBAC) matrix, Zero-Trust Data Loss Prevention (DLP) architecture, and cryptographic key governance enforced by BrowserAgent.

---

## AI Agent Safety & Threat Model

Deploying autonomous browser agents in production environments presents significant risks if left unconstrained. BrowserAgent enforces a defense-in-depth safety architecture:

```
+---------------------------------------------------------------------------------------------------+
|                                     INCOMING AGENT TASK PAYLOAD                                   |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
                      [ Domain Boundary Gate ] -- (ALLOWLIST_DOMAINS: metadata.domains + plan goto URLs)
                                                  |            (outside -> status blocked)
                                                  v
                      [ Caller Plan Validation ] -- (invalid plan -> HTTP 422, nothing stored)
                                                  |
                                                  v
                      [ Risk & Sensitive-Keyword Policy ] -- (recorded in metadata.policy)
                                                  |
                                                  v
                      [ Human-in-the-Loop Approval Gate ] -- (EVERY accepted task, any risk level:
                                                  |            pending_approval -> approver/admin)
                                                  v
                      [ Worker: browser_guard GovernedSession ]
                                                  |
                                                  +---> [ Context allowlist on every navigation ]
                                                  +---> [ DLP blur init script + event Redactor ]
                                                  +---> [ Control channel: pause / takeover / abort ]
                                                  +---> [ Heuristic self-healing + policy re-check ]
                                                  |
                                                  v
                                    [ Sanitized Artifact & Audit Store ]
                                  (AES-256-GCM Envelope Encryption + Redaction)
```

---

## Authentication & Role-Based Access Control (RBAC)

BrowserAgent supports multiple enterprise identity modes:

- **`AUTH_MODE=local`**: Issues HS256 developer tokens signed with `APP_SECRET_KEY`. Restricted exclusively to local development and testing.
- **`AUTH_MODE=jwks`**: Verifies external RS256/JWKS tokens via `AUTH_JWKS_URL` or auto-discovered through `AUTH_OIDC_ISSUER_URL`.
- **Enterprise OIDC Authorization Code Flow with PKCE**:
  - Implements OAuth 2.0 / OpenID Connect with **PKCE (RFC 7636)**.
  - Generates high-entropy random `code_verifier` and SHA-256 `code_challenge`, eliminating authorization code interception vulnerabilities.
  - Generates cryptographically secure `state` parameters to prevent Cross-Site Request Forgery (CSRF).
  - Encapsulates authenticated sessions in **HttpOnly, SameSite=Strict** secure cookies (`ba_session`), shielding credentials against XSS theft.

### RBAC Permission Matrix

| Operation / Endpoint Group | `creator` | `approver` | `operator` | `admin` |
| :--- | :---: | :---: | :---: | :---: |
| Create Task / Batch Matrix Task | :white_check_mark: | :x: | :x: | :white_check_mark: |
| Approve Pending Task | :x: | :white_check_mark: | :x: | :white_check_mark: |
| Read Task / Artifacts (non-trace) | :white_check_mark: | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Read Audit Timeline / Step Replay | :x: | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Download `trace` artifacts (unredacted) | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Scheduled Tasks (Create / Edit / Pause) | :white_check_mark: | :x: | :x: | :white_check_mark: |
| Scheduled Tasks (List / Evaluate Due) | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Scheduled Tasks (Run Now) | :white_check_mark: | :x: | :white_check_mark: | :white_check_mark: |
| Inspect Telemetry / Traces / Alerts | :x: | :x: | :white_check_mark: | :white_check_mark: |
| HITL Takeover (Pause / Interact / Resume) | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Online Task Abort | :x: | :x: | :white_check_mark: | :white_check_mark: |
| DLQ Single & Bulk Replay / Quarantine | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Session Vault List / Validate | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Session Vault One-Click Revoke | :x: | :x: | :x: | :white_check_mark: |
| Alert Webhook Test Dispatch | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Federation Forced Re-election | :x: | :x: | :x: | :white_check_mark: |
| Register SkillHub Capability | :x: | :x: | :x: | :white_check_mark: |

---

## Zero-Trust Dynamic DLP (Data Loss Prevention)

To prevent confidential enterprise secrets from leaking into execution artifacts, video recordings, or external telemetry pipelines, BrowserAgent implements a 3-tier DLP architecture:

1. **Source-Level CSS Gaussian Blur Masking (context level)**:
   - Since v1.5.0 the mask is part of the browser context, not of individual pages: the worker passes `DEFAULT_MASK_SELECTORS` to the `GovernedSession`, which installs them with `add_init_script` in every document and frame before first paint (`input[type="password"]` and the other masked selectors, `filter: blur(8px) !important`). It also covers popups, raw-page use and pages reached by human takeover.
   - All live WebSocket frames, WebM recordings, and PNG screenshots capture blurred pixels at the source. Even if recorded media is exfiltrated, cleartext credentials cannot be recovered.
2. **Dynamic Regex Secret Redaction**:
   - Every session event (and so every `guard.*` audit row, step `error`, extracted value and HTML artifact) passes through the core `Redactor` (`DLP_REDACT_TOKENS`); the platform DLP service also scrubs metadata and logs against high-entropy patterns (Bearer Tokens, JWTs, OpenAI API keys, AWS access keys, PEM certificates).
   - **Traces are the exception**: a Playwright `trace` artifact is never redacted (`unredacted: true`) and can only be downloaded by `operator` or `admin` (`403` otherwise).
3. **Recursive Metadata Sanitization**:
   - Before task metadata, step payloads, or audit trails are persisted to PostgreSQL or emitted to OpenTelemetry spans, dictionary keys containing sensitive names (`password`, `token`, `secret`, `authorization`) are scrubbed recursively.

---

## Bidirectional Remote Takeover (HITL) Governance

1. **Strict Tenant Scoping**: All takeover endpoints (`POST /v1/tasks/{id}/{pause,interact,resume}`) enforce strict matching between token tenant and task tenant, preventing cross-tenant interaction injection.
2. **Action Boundary**:
   - Human actions (`click`, `type`, `press`, `scroll`) are applied only while the session is paused.
   - They are bound by the context guards (allowlist, DLP mask), but **policy rules are not evaluated for human takeover actions**: the operator is trusted for what they do by hand.
   - Typed text is recorded as `[SECRET]` plus its length and added to the session's secret set, so it is redacted from later events.
3. **Automated Timeout Protection**:
   - A pause not resumed within `REMOTE_TAKEOVER_TIMEOUT_SECONDS` (default: 300s) **aborts** the task (`aborted`, `guard.control.aborted`).
4. **Non-Repudiation Audit Logging**:
   - Every pause, resume and human action is audited (`task.paused_for_hitl`, `task.resumed_from_hitl`, `guard.control.paused`, `guard.control.resumed` with `operator` and `duration_seconds`, `guard.human.action`).
5. **Transport**: commands travel through the Redis list `ba:control:{task_id}`; if Redis is unreachable the routes return `503` rather than silently dropping a command.

---

## Session Vault KMS Envelope Encryption

Playwright `storage_state` captures live authentication cookies and `localStorage` tokens, constituting high-value secrets.

- **Envelope Encryption**:
  - Each session payload is encrypted using a unique, cryptographically random 256-bit Data Encryption Key (DEK).
  - The plaintext DEK encrypts the session state using `AES-256-GCM`.
  - **Tenant Isolation via AAD**: Binds the `tenant_id` as Additional Authenticated Data (AAD) in the AES-GCM cipher. Any cross-tenant tampering or token substitution fails decryption verification immediately.
  - The DEK itself is encrypted using a Key Encryption Key (KEK) managed by the designated KMS provider (Local Keystore, AWS KMS, or HashiCorp Vault Transit).
- **Fail-Closed KMS (v1.5.0)**:
  - No provider has a fallback key: missing AWS credentials, a Vault network error, an empty `VAULT_TOKEN` or a malformed response raise `KmsError`, so a session is never encrypted under a built-in key. (Before v1.5.0 the AWS driver silently fell back to a mock key, and the Vault driver always used one.)
  - The local key must be exactly 32 bytes; no padding or truncation.
  - Unencrypted (plaintext) session payloads are rejected; there is no legacy plaintext path.
  - `GET /v1/ops/kms/status` performs a real round trip and reports `unavailable` with the error; `/readyz` reports `checks.kms`.
  - `GET /v1/sessions` marks sessions that no longer decrypt as `invalid` with `invalid_reason`.
- **Session Revocation**: One-click revocation (`DELETE /v1/sessions/{session_name}`) requires `admin` role, logs a `session.revoked` audit entry, and immediately prevents worker reuse.

---

## Policy Engine & Network Egress Boundaries

- **Strict Domain Boundary**: Checked at submission (`metadata.domains` → `domain not allowlisted`, plan `goto` URLs → `plan url not allowlisted`, status `blocked`) and again by the session on every navigation at context level (main frame, sub-frames, popups, redirect hops, human clicks). An empty `ALLOWLIST_DOMAINS` denies everything; `*` allows all hosts explicitly.
- **Approval Gate for Every Task**: every task the policy accepts enters `pending_approval`, **including low-risk tasks**; nothing is queued automatically. `high`/`critical` risk and sensitive keywords are recorded in `metadata.policy` as requiring manual approval.
- **Plans Carry No Credentials**: caller-supplied plans are stored and audited in plaintext (`tasks.metadata.plan`, step `input_data`). Never place passwords or tokens in a plan; log in by human takeover and reuse the session through the Session Vault.
- **Prompt Injection Defense**: Evaluates task instructions against adversarial injection signatures before plan dispatch.

---

## Governed Session Core (`browser_guard`) Defaults

The core library is fail-closed by default; since v1.5.0 the platform worker runs every task on it:

| Area | Default behaviour |
| :--- | :--- |
| Domain allowlist | `allow_domains` is required. An empty list **denies every navigation**; allowing all hosts requires the explicit value `["*"]`. Matching is exact host or subdomain, case-insensitive. Only `http`, `https` and `about:blank` are navigable (`file:`, `data:`, `javascript:` raise `NavigationBlocked`). |
| Navigation enforcement | Context-wide: main frame, sub-frames, popups, redirect hops, raw page navigation and human clicks. Blocked navigations are cancelled (`204`) without any request reaching the disallowed host, and recorded as `navigation.blocked` (with `main_frame`). Each redirect `Location` is resolved to a canonical absolute URL before the check and the browser is handed only that URL; ambiguous values (backslashes, whitespace or control characters, userinfo, non-ASCII or percent-encoded hosts, invalid ports) are blocked. Subresources are unrestricted unless `subresources="allowlist"`. Service workers are blocked. **Not covered** by the route guard: Playwright API requests (`page.request`, `context.request`) made through `raw_page()`, and WebSocket connections. |
| Approval | A `require_approval` decision with no configured gate is **denied** (`DenyApprovalGate`). An approval that times out is a denial (`ApprovalTimeout`). |
| Policy errors | A policy that raises or returns an invalid value counts as `deny`. |
| Audit sink | If an event cannot be recorded, the action does not run and `AuditUnavailable` is raised (`audit_failure="block"`). `"warn"` must be chosen explicitly. |
| Secrets | Arguments flagged secret (`fill(..., secret=True)`), text typed by a human operator and the current values of text-like masked fields are replaced by `[SECRET]` in every event, error message, extracted text, observation and HTML artifact of the session (values shorter than 4 characters are hidden only in their own request, so they cannot turn ordinary words into placeholders); identifiers and enumerations in event payloads (`request_id`, `kind`, `verdict`, `source`, `status`, ...) are never rewritten. Regex rules (bearer, API key, card, SSN, password key-value, JWT) also apply. |
| DLP mask | CSS blur installed by context init script in every document and frame before first paint. It protects pixels (screenshots, video, live frames), not DOM values. |
| Recording | Video and Playwright tracing are **off by default**. A trace contains unredacted action arguments, DOM snapshots and network bodies, so it is always written with `unredacted: true`; the secret guarantees above do not cover traces. |
| Human takeover | Human actions are recorded (`human.action`) and bound by the context guards, but `RulePolicy` rules are **not** evaluated for them. A pause that times out aborts the session. |
| Session vault | AES-256-GCM envelope encryption with the scope as AAD. `LocalKmsProvider` requires a key of exactly 32 bytes (no padding or truncation); unencrypted or undecryptable entries raise `VaultError`; a `use_session` that cannot be loaded stops the session from opening. Entries written by the platform with a valid 32-byte local key still decrypt; entries written under a padded key or the platform's mock keys do not (no legacy path). |
| `raw_page()` | Allowed but flagged: `raw.accessed` is recorded and every later event carries `action_level_governed: false`; only context-level guards apply to raw use. |

---

## Production Security Checklist

- [ ] Do not use default `APP_SECRET_KEY` in production environments.
- [ ] Set `AUTH_LOCAL_TOKENS_ENABLED=false` and configure `AUTH_MODE=jwks` with a production IdP.
- [ ] Ensure `RELIABILITY_STORE=redis` and `ARTIFACT_BACKEND=s3`.
- [ ] For Kubernetes deployments, mount sensitive variables from Kubernetes Secrets backed by cloud KMS.
- [ ] Enable `DLP_ENABLED=true`, `DLP_MASK_PASSWORDS=true`, and `DLP_REDACT_TOKENS=true`.
- [ ] Set `ALLOWLIST_DOMAINS` to the hosts tasks need (not empty, avoid `*`); check `/readyz` `checks.allowlist`.
- [ ] Use a 32-byte `KMS_MASTER_KEY` or a working AWS / Vault Transit key; check `GET /v1/ops/kms/status` returns `active`.
- [ ] Keep `record_trace` off unless needed; traces are unredacted.

---

## Open Items (v1.5.0)

- **Live-stream WebSocket is not authenticated**: `WS /v1/tasks/{task_id}/live-stream` accepts any client that knows the task id and streams its frames (masked fields are blurred, but other page content is visible). Restrict network access to the API until authentication is added.
- **Human takeover actions are not policy-checked** (by design, see above).
- **Vault KMS provider** is tested against a stubbed Transit transport only, not a live Vault server.
