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
                      [ Domain Boundary Gate ] -- (Strict ALLOWLIST_DOMAINS)
                                                  |
                                                  v
                      [ Prompt Injection & Risk Gate ] -- (Evaluate Risk Tiers)
                                                  |
                          +-----------------------+-----------------------+
                          |                                               |
                          | (Risk <= Low)                                 | (Risk >= Medium)
                          v                                               v
                 [ Automatic Queue ]                          [ Human-in-the-Loop Approval Gate ]
                          |                                               | (Operator Approval)
                          +-----------------------+-----------------------+
                                                  |
                                                  v
                                      [ Worker Playwright Execution ]
                                                  |
                                                  +---> [ Zero-Trust Dynamic DLP CSS Blurring ]
                                                  +---> [ Real-Time Reverse Takeover Channel ]
                                                  +---> [ Deterministic Heuristic Self-Healing ]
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
| Read Task / Audits / Artifacts | :white_check_mark: | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Scheduled Tasks (Create / Edit / Pause) | :white_check_mark: | :x: | :x: | :white_check_mark: |
| Scheduled Tasks (Run Now / Trigger) | :white_check_mark: | :x: | :white_check_mark: | :white_check_mark: |
| Inspect Telemetry / Traces / Alerts | :x: | :x: | :white_check_mark: | :white_check_mark: |
| HITL Takeover (Pause / Interact / Resume) | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Online Task Abort | :x: | :x: | :white_check_mark: | :white_check_mark: |
| DLQ Single & Bulk Replay / Quarantine | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Session Vault Validate | :x: | :x: | :white_check_mark: | :white_check_mark: |
| Session Vault One-Click Revoke | :x: | :x: | :x: | :white_check_mark: |
| Alert Webhook Test Dispatch | :x: | :x: | :x: | :white_check_mark: |
| Federation Forced Re-election | :x: | :x: | :x: | :white_check_mark: |
| Register SkillHub Capability | :x: | :x: | :x: | :white_check_mark: |

---

## Zero-Trust Dynamic DLP (Data Loss Prevention)

To prevent confidential enterprise secrets from leaking into execution artifacts, video recordings, or external telemetry pipelines, BrowserAgent implements a 3-tier DLP architecture:

1. **Source-Level CSS Gaussian Blur Masking**:
   - During Playwright page initialization and dynamic navigation, the DLP service automatically injects protective CSS rules into DOM frames: targeting `input[type="password"]` and configured secret selectors with `filter: blur(8px) !important`.
   - All live WebSocket frames, WebM recordings, and PNG screenshots capture blurred pixels at the source. Even if recorded media is exfiltrated, cleartext credentials cannot be recovered.
2. **Dynamic Regex Secret Redaction**:
   - Outbound text streams, step outputs, and terminal logs are continuously filtered against high-entropy patterns (Bearer Tokens, JWTs, OpenAI API keys, AWS access keys, PEM certificates), replacing matches with `[REDACTED_TOKEN]` or `sk-[REDACTED_KEY]`.
3. **Recursive Metadata Sanitization**:
   - Before task metadata, step payloads, or audit trails are persisted to PostgreSQL or emitted to OpenTelemetry spans, dictionary keys containing sensitive names (`password`, `token`, `secret`, `authorization`) are scrubbed recursively.

---

## Bidirectional Remote Takeover (HITL) Governance

1. **Strict Tenant Scoping**: All takeover endpoints (`POST /v1/tasks/{id}/{pause,interact,resume}`) enforce strict matching between token tenant and task tenant, preventing cross-tenant interaction injection.
2. **Action Boundary Validation**:
   - Restricts commands strictly to validated action types (`click`, `type`, `press`).
   - Mouse click coordinates (X, Y) are strictly validated against active viewport boundaries.
   - Text keystrokes undergo DLP regex sanitization before injection.
3. **Automated Timeout Protection**:
   - Paused takeover states enforce a maximum timeout (`REMOTE_TAKEOVER_TIMEOUT_SECONDS`, default: 300s). If an operator abandons a paused session, the system automatically aborts or resumes the workflow, logging an audit exception.
4. **Non-Repudiation Audit Logging**:
   - Every human intervention records operator identity, IP address, timestamps, intervention duration, and discrete actions performed.

---

## Session Vault KMS Envelope Encryption

Playwright `storage_state` captures live authentication cookies and `localStorage` tokens, constituting high-value secrets.

- **Envelope Encryption**:
  - Each session payload is encrypted using a unique, cryptographically random 256-bit Data Encryption Key (DEK).
  - The plaintext DEK encrypts the session state using `AES-256-GCM`.
  - **Tenant Isolation via AAD**: Binds the `tenant_id` as Additional Authenticated Data (AAD) in the AES-GCM cipher. Any cross-tenant tampering or token substitution fails decryption verification immediately.
  - The DEK itself is encrypted using a Key Encryption Key (KEK) managed by the designated KMS provider (Local Keystore, AWS KMS, or HashiCorp Vault).
- **Session Revocation**: One-click revocation (`DELETE /v1/sessions/{session_name}`) requires `admin` role, logs a `session.revoked` audit entry, and immediately prevents worker reuse.

---

## Policy Engine & Network Egress Boundaries

- **Strict Domain Boundary**: Tasks cannot navigate outside `ALLOWLIST_DOMAINS`. Unlisted domain requests are rejected immediately.
- **Risk Evaluation Gates**: Tasks evaluated with elevated risk levels automatically enter `pending_approval` and require authorized operator sign-off before execution.
- **Prompt Injection Defense**: Evaluates task instructions against adversarial injection signatures before plan dispatch.

---

## Governed Session Core (`browser_guard`) Defaults

The core library (Phase 1; the platform does not use it yet) is fail-closed by default:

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
