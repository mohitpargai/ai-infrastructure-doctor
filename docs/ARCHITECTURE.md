# Architecture — AI Infrastructure Doctor

## 1. Goals and non-goals

**Goals**

1. Diagnose a public website safely and repeatably from a single authorized URL.
2. Turn raw evidence into prioritized findings, deterministic root-cause candidates, and actionable fixes.
3. Monitor user-authorized HTTP endpoints and servers continuously, with stateful incidents.
4. Observe LLM usage (latency, errors, tokens, estimated cost) across providers.
5. Keep tenant data isolated, secrets encrypted, and outbound requests SSRF-safe.

**Non-goals**

- A general-purpose vulnerability scanner or exploit framework.
- Arbitrary command execution on monitored servers.
- Multi-region probing (single worker region in this version).
- Training or hosting models. The AI layer is a consumer of OpenAI-compatible APIs.

## 2. Runtime topology

```
                    ┌──────────────────────────────┐
   Browser ────────▶│ nginx (SPA + /api reverse)   │
                    └──────────────┬───────────────┘
                                   │
                         ┌─────────▼──────────┐
                         │ FastAPI (API)      │
                         │ auth, CRUD, ingest │
                         └────┬──────────┬────┘
                              │          │
                ┌─────────────▼──┐   ┌───▼────────────────┐
                │ PostgreSQL 17  │   │ Worker process      │
                │ all tenant data│   │ diagnostics queue   │
                └───────▲────────┘   │ monitors scheduler  │
                        │            │ retention           │
                        │            └───┬─────────────┬───┘
                        │                │             │
                        │       ┌────────▼──────┐  ┌───▼─────────────┐
                        │       │ Target website│  │ LLM provider    │
                        │       │ (authorized)  │  │ (OpenAI-compat) │
                        │       └───────────────┘  └─────────────────┘
                        │
             ┌──────────┴──────────┐
             │ Server agent (push) │  outbound HTTPS + bearer token
             └─────────────────────┘
```

The API and the two workers are separate processes built from the same image. They coordinate exclusively through PostgreSQL (`FOR UPDATE SKIP LOCKED`), so horizontal scaling does not require a broker. The frontend is a static build served by nginx, which proxies `/api` to FastAPI.

## 3. Module boundaries

### 3.1 API layer (`app/api`)

Thin HTTP adapters: validation, authorization, pagination, error mapping. Business logic lives in services. Routers:

| Router | Responsibility |
| --- | --- |
| `/auth` | Register (user + org), login, refresh rotation, logout, current user |
| `/orgs` | Organizations, memberships, audit log, ingest keys |
| `/orgs/{id}/projects` | Projects and targets |
| `/orgs/{id}/targets/{id}/diagnostics` | Queue runs, list/read reports |
| `/orgs/{id}/monitors` | HTTP monitors, checks, incidents |
| `/orgs/{id}/agents` | Agent registration, tokens, metric history |
| `/orgs/{id}/llm` | Providers, health checks, request ledger, analytics |
| `/orgs/{id}/recommendations` | Recommendations and status transitions |
| `/orgs/{id}/overview` | Dashboard aggregates |
| `/ingest` | Machine authentication for agents and LLM telemetry |

Org-scoped routes resolve membership in a dependency. Every query includes an `org_id` predicate; cross-tenant access returns `404` to avoid resource enumeration.

### 3.2 Domain services (`app/services`)

- `ssrf.py` — URL parsing, DNS resolution, IP policy, port policy, redirect validation.
- `fetcher.py` — IP-pinned HTTP client, redirect loop, body caps, timing, TLS inspection.
- `diagnostics/` — check registry, orchestrator, scorer, rule-based root-cause engine.
- `ai/` — provider client, prompt construction, schema validation, fallback behavior.
- `monitoring/` — monitor claim/execute/state-machine, incident lifecycle.
- `llm_observability/` — ingest validation, pricing, aggregation queries.
- `crypto.py` — Fernet encryption for provider credentials.

## 4. Data model

All IDs are UUID v4. All timestamps are UTC (`timestamptz`). Tables carry `created_at`; mutable operational tables carry `updated_at`.

```
users ──< memberships >── organizations ──< projects ──< targets
                                   │            │           │
                                   │            │           ├──< diagnostic_runs ──< check_results
                                   │            │           │                     └──< findings
                                   │            │           │                     └──< ai_analyses
                                   │            │           ├──< monitors ──< monitor_checks
                                   │            │           │            └──< incidents
                                   │            │           └──< agents ──< server_samples
                                   │            └──< ingest_keys
                                   ├──< llm_providers ──< llm_requests
                                   └──< audit_logs
```

Key invariants:

- `memberships (user_id, org_id)` unique; roles: `owner`, `admin`, `member`, `viewer`.
- `targets.org_id` and `targets.project_id` are both stored and checked in queries for defense in depth.
- `targets.authorized` must be true before a diagnostic or monitor can run; the API rejects otherwise.
- `diagnostic_runs.status`: `queued → running → completed | failed`.
- Claiming uses `SELECT ... FOR UPDATE SKIP LOCKED`, so a run is executed by exactly one worker.
- `monitor_checks` are append-only; `monitors` stores current state and `consecutive_failures`.
- `llm_requests.request_id` is unique per organization for idempotent ingest.
- Refresh tokens and agent/ingest tokens are stored only as SHA-256 hashes.

### 4.1 Retention

The worker deletes `monitor_checks` and `server_samples` older than `RETENTION_DAYS` (default 14) and completed diagnostic runs older than 90 days, keeping the most recent run per target. This is a best-effort maintenance loop, not a compliance archive.

## 5. Diagnostic pipeline

1. **Authorize** — membership + target ownership + `authorized` flag.
2. **Validate** — parse URL, reject credentials/Fragments, enforce scheme/port, resolve DNS, reject any non-global address, pin one validated IP.
3. **Queue** — persist `diagnostic_runs` as `queued`.
4. **Worker claim** — atomic claim, mark `running`.
5. **Probe** — run checks concurrently with per-check timeouts:
   - `dns` (A/AAAA/CNAME/NS)
   - `tls` (certificate, chain validity, expiry, protocol, cipher)
   - `http` (status, timing, peer IP, headers, capped body)
   - `redirects` (chain, downgrade, loop)
   - `security_headers`, `cookies`, `content`, `performance`
   - `robots_sitemap`
   - `availability` (small latency sample)
   - `sensitive_paths` (fixed HEAD list, 200/206 only)
6. **Score** — weighted category scores → 0–100 and letter grade.
7. **Rule-based RCA** — evidence-linked root-cause candidates with confidence.
8. **AI enrichment (optional)** — structured JSON, validated by Pydantic; failures are recorded and never break the run.
9. **Persist** — checks, findings, AI ledger entry, recommendations.
10. **Report** — frontend polls run status and renders evidence.

Every outbound request re-runs SSRF validation. Redirects are followed manually, one hop at a time, each hop validated and pinned independently. See `docs/SECURITY.md` for the IP-pinning design.

## 6. AI design

The AI layer is deliberately untrusted:

- Inputs contain only the target's public URL, check outcomes, headers, and truncated body-derived metadata. No user PII, no credentials, no tokens.
- The model must return a JSON object matching a strict schema: summary, root causes with confidence, recommendations with priority/effort.
- Invalid JSON, timeout, provider error, or schema violation → run is still completed; `ai_analyses.status` records the failure; deterministic RCA remains.
- The model may not invent metrics: the prompt contains evidence IDs, and the API exposes only evidence provided by checks.
- Provider keys are encrypted at rest with Fernet and never returned in API responses.
- Every AI attempt — including failures — writes to `llm_requests` so the observability dashboard reflects real usage.

Provider resolution order: org's enabled default provider → server-level environment fallback → AI disabled.

## 7. Monitoring design

**HTTP monitors**: each monitor has an interval (minimum 60 s), timeout, expected status codes, and latency threshold. The worker claims due monitors, fetches with the same SSRF-safe client, records the check, and applies the state machine:

```
unknown ──success──▶ up ──3 consecutive failures──▶ down ──success──▶ up
                     │                                   │
                     └──── latency > threshold ──▶ degraded
```

`down`/`degraded` transitions open incidents; recovery resolves them. Incident transitions are stored, not inferred only in the UI.

**Server agent**: a small Python process reads `psutil` metrics and pushes them over HTTPS with a per-agent bearer token. The server stores only the last N days of samples, computes current health against thresholds, and shows agent staleness based on `last_seen_at`. The agent has no inbound listener.

## 8. LLM observability

- `POST /api/v1/ingest/llm` accepts a batch (≤100) of request records, authenticated by an org ingest key.
- Records capture provider, model, status, latency, token counts, optional cost, error code, and a free-form metadata object (size-limited).
- Analytics aggregate error rate, p50/p95 latency, tokens, and estimated cost grouped by provider/model and time bucket.
- Cost is calculated only when the caller supplies `cost_usd` or the operator supplies pricing in `LLM_PRICING_JSON`; otherwise `null`.
- Provider health checks call the provider's `/models` endpoint with a short timeout and record the result.

## 9. Frontend architecture

- Vite + React 19 + TypeScript, React Router, TanStack Query.
- Access token held in memory; refresh token in an `HttpOnly`, `SameSite=Lax` cookie scoped to `/api/v1/auth`.
- A single API client performs one transparent refresh on `401`, then redirects to login.
- Org context is explicit in routes and every request; an org switcher updates the cached query namespace.
- All screens call real endpoints and render loading/empty/error states. Charts are dependency-free SVG components.
- No secrets are embedded in the bundle; only `VITE_API_BASE_URL` (default same-origin).

## 10. Reliability and observability

- `/health/live` (process) and `/health/ready` (DB connectivity).
- Structured JSON logs with request IDs; secrets and bodies are never logged.
- Audit records for authentication, org membership, target creation, key creation/revocation, and diagnostics.
- Worker heartbeat rows (`worker_heartbeats`) let the dashboard show whether diagnostics/monitors are actually being processed. Stale heartbeats surface as a visible warning instead of silent queue growth.

## 11. Deployment

Docker Compose services:

| Service | Responsibility |
| --- | --- |
| `db` | PostgreSQL 17 with a named volume and `pg_isready` health check; not published to the host |
| `migrate` | One-shot `alembic upgrade head`; must exit successfully before API or workers start |
| `api` | FastAPI; DB readiness health check; loopback-only host port for local debugging |
| `diagnostics-worker` | Claims queued diagnostic runs and performs AI enrichment |
| `monitoring-worker` | Executes due HTTP monitors and runs the hourly retention loop |
| `web` | nginx serving the SPA, proxying `/api` and health routes, adding browser security headers and gzip |

The API and all workers share one image built from `backend/Dockerfile` and differ only in command. A dedicated migration service avoids concurrent `alembic upgrade` runs when multiple backend processes start together. nginx resolves the `api` service through Docker DNS at request time. TLS termination is expected at an upstream load balancer; the Compose stack is HTTP-only for local deployment, and production settings require an HTTPS origin, secure cookies, strong secrets, and private-network switches disabled.

**Verification status**: Docker is not installed on the build machine. Compose and Dockerfiles are reviewable artifacts, not build-verified. The Compose YAML parses locally, but no image was built or run. Local verification uses Windows-native Python/Node/PostgreSQL.

## 12. Phased delivery

| Phase | Scope | Gate |
| --- | --- | --- |
| 0 | Environment analysis, architecture, scaffold | Docs committed |
| 1 | Config, DB, migrations, auth, tenancy | Auth/tenancy tests green |
| 2 | SSRF + fetcher | SSRF/pinning tests green |
| 3 | Diagnostics + scoring + deterministic RCA | Engine tests green against local server |
| 4 | AI analysis + LLM ledger | Fake-provider tests green |
| 5 | Monitoring + agent | Monitor/agent tests green |
| 6 | Dashboard UI | Production build + API smoke |
| 7 | Docker, docs, hardening | Compose/Dockerfiles authored; Docker build honestly marked unverified |
