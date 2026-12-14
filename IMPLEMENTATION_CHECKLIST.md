# Implementation checklist

Legend: **[x] verified** — covered by tests or a recorded manual run. **[~] implemented, not yet verified** — code exists but a gate has not passed. **[ ] not implemented / blocked**.

Verification snapshot on the build machine: backend suite **93 passed, 1 skipped** (the skipped test is the opt-in live HTTPS check), frontend production build passes, and a manual browser smoke test exercised auth, targets, diagnostics, recommendations, monitors, agents, ingest, and LLM providers. Docker and Git are not installed, so their gates remain open.

## Phase 0 — Analysis and design

- [x] Development environment inspected (OS, CPU/RAM, Python, Node, PostgreSQL, Docker, Git)
- [x] Architecture document (`docs/ARCHITECTURE.md`)
- [x] Security/threat model (`docs/SECURITY.md`)
- [x] Repository scaffold
- [x] Configuration and `.env.example`

## Phase 1 — Core platform, auth, tenancy

- [x] Settings with production safety validation
- [x] Async SQLAlchemy engine/session, naming conventions
- [x] Models: users, orgs, memberships, projects, targets, runs, checks, findings, AI analyses
- [x] Models: monitors, incidents, agents, samples, LLM providers/requests, ingest keys, audit, refresh tokens
- [x] Alembic initial migration
- [x] Argon2id password hashing
- [x] JWT access tokens, rotating refresh tokens with reuse detection
- [x] Register/login/refresh/logout/me endpoints
- [x] Org-scoped authorization dependency
- [x] Audit logging
- [x] In-process login rate limiting
- [x] Tests: auth lifecycle, refresh reuse, cross-org isolation
- [x] Tests run against real PostgreSQL 17

## Phase 2 — Safe outbound fetching

- [x] URL validation (scheme, userinfo, ports, host rules)
- [x] Global-IP policy and metadata range denials
- [x] DNS resolution validation (fail if any address is non-global)
- [x] IP-pinned transport (httpcore network backend)
- [x] Manual redirects with per-hop revalidation
- [x] Body caps, timeouts, `trust_env=False`
- [x] Peer-address verification
- [x] Tests: private/loopback/link-local/metadata literals, encoded IP forms, DNS rebinding, redirect SSRF, port policy, pinning
- [x] Integration test against real HTTPS with certificate verification (opt-in, recorded as passing)

## Phase 3 — Diagnostics engine

- [x] DNS check
- [x] TLS certificate/protocol check
- [x] HTTP status/timing check
- [x] Redirect analysis
- [x] Security headers check
- [x] Cookie flags check
- [x] HTML content quality check
- [x] Performance budget check
- [x] robots.txt / sitemap check
- [x] Availability sampling check
- [x] Sensitive-path HEAD checks
- [x] Weighted scoring and grade
- [x] Deterministic root-cause rules with evidence
- [x] Diagnostic queue (Postgres `SKIP LOCKED`) + worker
- [x] Authorization attestation enforced
- [x] API endpoints for queue/list/detail
- [x] Tests: engine against loopback fixture site, scoring, RCA, queue claim concurrency

## Phase 4 — AI analysis and LLM observability

- [x] OpenAI-compatible provider client
- [x] Strict JSON schema validation of AI output
- [x] Deterministic fallback on timeout/error/invalid output
- [x] Prompt minimizes data and binds output to evidence
- [x] AI calls recorded in LLM request ledger
- [x] Provider CRUD with encrypted keys
- [x] Provider health check
- [x] LLM telemetry ingest (batch, idempotent)
- [x] Analytics: error rate, p50/p95 latency, tokens, estimated cost
- [x] Operator-supplied pricing (no invented costs)
- [x] Tests: fake OpenAI-compatible provider, invalid JSON, failure ledger, ingest auth, analytics

## Phase 5 — Monitoring

- [x] HTTP monitor CRUD
- [x] Monitor scheduler with atomic claim
- [x] Up/degraded/down state machine and incidents
- [x] Server agent script (psutil, push-only)
- [x] Agent registration, one-time token, revocation
- [x] Agent ingest authentication + rate limiting
- [x] Server metrics storage, staleness, thresholds
- [x] Worker heartbeat surfaced to dashboard
- [x] Retention loop
- [x] Tests: monitor transitions, incidents, agent auth, ingest validation, claim concurrency

## Phase 6 — Dashboard

- [x] Auth flows (register/login/refresh/logout)
- [x] Dashboard overview
- [x] Targets and diagnostic runs with live polling
- [x] Run detail: checks, findings, RCA, AI report
- [x] Monitors and incidents
- [x] Agents and metric history
- [x] LLM observability and providers
- [x] Recommendations workflow
- [x] Org switcher and role-aware UI
- [x] Responsive design, loading/empty/error states
- [x] `npm run build` passes
- [x] Manual browser smoke test against running stack

## Phase 7 — Deployment and documentation

- [~] Backend Dockerfile (API, migration job, and workers share one image)
- [~] Frontend Dockerfile + nginx
- [~] docker-compose with PostgreSQL health check, one-shot migration service, API, diagnostics worker, monitoring worker, and web
- [x] README, architecture, security docs
- [x] `.env.example`
- [ ] **Docker build/run verified** — blocked: Docker is not installed on the build machine. The Compose file was parsed as YAML; no image was built.
- [ ] Git repository initialized — blocked: Git is not installed on the build machine.
- [x] Full test suite green

## Known gaps (deliberately out of scope)

- Email delivery, password reset, invitations, MFA, SSO
- Multi-region probes
- Redis-backed distributed rate limiting
- Billing/subscriptions
- Kubernetes manifests
- Browser-based synthetic journeys
