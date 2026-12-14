# Security model — AI Infrastructure Doctor

## 1. Threat model (summary)

| Threat | Control |
| --- | --- |
| SSRF to internal services / cloud metadata | Scheme/port/host allowlist, DNS validation against global-IP policy, IP pinning at connect time, manual redirect revalidation, peer verification |
| DNS rebinding | Connection is pinned to the validated IP; hostname is used only for `Host`/SNI/certificate verification |
| Cross-tenant data access | Org-scoped routes, membership dependency, `org_id` predicates, 404 on foreign resources |
| Credential theft from DB | Fernet-encrypted provider keys; SHA-256 hashed agent/ingest/refresh tokens; Argon2id passwords |
| Refresh-token replay | Rotation, hashed storage, reuse detection revokes the whole token family |
| XSS/session theft | Access token in memory; refresh cookie `HttpOnly` + `SameSite=Lax`; strict CSP on the SPA; no `dangerouslySetInnerHTML` |
| CSRF | Same-origin JSON API, CORS allowlist, `Origin` check on cookie-authenticated endpoints |
| Brute force | Per-IP+email login limiter, generic auth errors, audit logs |
| Malicious target content | Body cap, no script execution, HTML parsed with stdlib parser, output escaped by React |
| Prompt injection from scanned pages | Page content is never trusted as instructions; only structured evidence is sent, and model output is schema-validated |
| Abuse of scanning | Required authorization attestation, org rate limits, role restrictions |
| Sensitive-path scan misuse | Fixed short path list, `HEAD` only, no payloads, authorization flag enforced |

## 2. SSRF protection design

SSRF is the highest-risk capability here, so the fetcher is built around a deny-by-default policy.

### 2.1 URL validation (`app/services/ssrf.py`)

1. Accept only `http` and `https`.
2. Reject userinfo (`user:pass@host`), fragments, and control characters.
3. Reject malformed hosts, percent-encoded hosts, and single-label hostnames (no dot), except an explicit test allowlist.
4. Reject literal IPs unless they are globally routable.
5. Resolve the hostname with the system resolver (`getaddrinfo`).
6. **Reject the URL if *any* resolved address is non-global** — a split-horizon answer containing `127.0.0.1` fails the whole request.
7. Enforce the configured port allowlist (default `80,443`).
8. Normalize the URL and return the validated addresses plus the chosen pin.

Non-global policy is implemented with Python's `ipaddress.is_global` plus explicit denials for metadata endpoints, IPv4-mapped IPv6, NAT64, 6to4, Teredo, benchmarking, documentation, CGNAT, and multicast ranges. IPv6 zone identifiers are rejected.

### 2.2 IP pinning (`app/services/fetcher.py`)

Validating DNS and then letting the HTTP library resolve again creates a TOCTOU window. Instead:

- A custom `httpcore.AsyncNetworkBackend` receives a per-request map `{hostname: validated_ip}`.
- `connect_tcp` refuses any host not in the map and dials the validated IP directly.
- The original hostname is still used for the `Host` header, TLS SNI, and certificate hostname verification, so TLS remains correct.
- Each request uses a fresh pool; connections are not reused across validation contexts.
- After the response, the peer address is checked against the validated set as defense in depth.

Production configuration must leave `SSRF_ALLOW_PRIVATE_NETWORKS=false`. The switch exists only so tests can exercise the real network stack against a loopback fixture server.

### 2.3 Redirects

Redirects are not delegated to httpx. The fetcher reads `Location`, resolves it relative to the current URL, validates it from scratch (DNS + IP policy + port), and repeats up to `max_redirects`. This prevents:

- `https://public.example` → `http://169.254.169.254/`
- `https://public.example` → `http://localhost:6379/`
- redirect loops (hop cap + visited set)

HTTPS→HTTP downgrades are allowed only when explicitly enabled for a run but always produce a finding.

### 2.4 Response handling

- `trust_env=False` disables proxy environment variables that could bypass pinning.
- Connect/read/total timeouts are enforced.
- Response bodies are streamed and capped (default 2 MB); exceeding the cap truncates parsing and raises an informational finding.
- Only `text/html`/`application/xhtml+xml` is parsed as HTML; other content types are recorded without interpretation.
- `Set-Cookie`, headers, and HTML are treated as untrusted data and never logged in full.

## 3. Authentication

- Passwords: Argon2id via `pwdlib`; minimum 12 characters, maximum 256; no composition rules.
- Access token: JWT HS256, 15 minutes, `sub`, `org`-independent membership checks on each request, `jti`, `iat`, `exp`, `typ=access`.
- Refresh token: 32 random bytes, base64url; only SHA-256 hash stored. 30-day lifetime, rotated on every refresh, grouped by `family_id`. Presenting a rotated token revokes the family.
- Logout revokes the presented refresh token and clears the cookie.
- Failed logins are rate-limited in-process (5 per 5 minutes per IP+email). This is per instance; multi-replica deployments need a shared limiter.
- Registration creates a personal organization and `owner` membership atomically.
- No email verification, password reset, MFA, or SSO is implemented.

## 4. Authorization

Roles:

| Role | Capabilities |
| --- | --- |
| `owner` | Everything, including org deletion and role changes |
| `admin` | Projects, targets, keys, providers, monitors, agents |
| `member` | Create/edit targets, run diagnostics, acknowledge recommendations |
| `viewer` | Read-only |

Ingest endpoints are not cookie-authenticated: they require a bearer agent token or `X-Ingest-Key`. Tokens are org-scoped, hashed at rest, displayed exactly once, and support revocation.

## 5. Secrets at rest

- `SECRET_ENCRYPTION_KEY` is a Fernet key supplied via environment. It is never logged or returned by the API.
- LLM API keys are encrypted before persistence and decrypted only for an outbound provider call.
- Agent and ingest tokens are stored as SHA-256 hashes; the plaintext is returned once at creation.
- `.env` is git-ignored. `.env.example` contains placeholders only.
- The application refuses to start in production with default/blank secrets, short JWT secrets, non-HTTPS frontend origin, or insecure cookies.

## 6. Transport and browser security

- CORS restricted to `FRONTEND_ORIGIN`, credentials allowed.
- Cookie: `HttpOnly`, `SameSite=Lax`, `Secure` in production, path `/api/v1/auth`.
- CSP for the deployed SPA: `default-src 'self'`; scripts self-hosted (Vite emits files, no inline scripts); `style-src 'self' 'unsafe-inline'` because the SVG charts and progress bars set element style attributes; `connect-src 'self'`; `img-src 'self' data:`; `frame-ancestors 'none'`.
- nginx and API middleware set `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Permissions-Policy`. The API sends HSTS when production/secure-cookie mode is enabled; the TLS terminator should also send HSTS.
- nginx serves hashed assets with immutable caching and `index.html` with `no-store`.

## 7. Logging and audit

- JSON logs include request id, method, path, status, duration, and user/org IDs when available. Authorization headers, cookies, query strings containing tokens, API keys, and response bodies are redacted.
- `audit_logs` records authentication events, org changes, target/key/provider creation and revocation, diagnostic queueing, and role changes.
- Client IP is taken from the socket unless a trusted proxy is configured; `X-Forwarded-For` is not trusted by default.

## 8. Known limitations

1. Docker artifacts are unbuilt on this machine; security properties of the container images are not verified here.
2. In-process rate limiting does not coordinate across replicas.
3. No MFA, SSO, email verification, or password reset.
4. Single-region probing can be blocked by geo/WAF rules; false positives are possible.
5. LLM output is advisory. It is schema-validated and evidence-bound, but not guaranteed correct.
6. Sensitive-path checks are intentionally shallow; they are not a substitute for a vulnerability assessment.
7. Database backups, TLS termination, and secret-manager integration are deployment responsibilities.

## 9. Reporting a vulnerability

Do not open a public issue for security reports. Contact the maintainer privately with reproduction steps and affected versions.
