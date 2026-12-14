# AI Infrastructure Doctor

**Website diagnostics, authorized infrastructure monitoring, and LLM observability in one operations console.**

Built by **Mohitunii**.

> Status: phases 1–6 are implemented and verified by the test suite plus a manual browser smoke test. Phase 0 (production blockers) and Phase 1 (diagnostic scoring and evidence accuracy) hardening from the security review are also implemented; see [Diagnostic scoring and evidence](#diagnostic-scoring-and-evidence). Every feature in [IMPLEMENTATION_CHECKLIST.md](IMPLEMENTATION_CHECKLIST.md) is marked either **verified** (exercised by tests or a recorded manual run) or **not verified**. The Docker artifacts are authored but cannot be built on the development machine because Docker is not installed; that is stated explicitly rather than implied. Git is not initialized on the build machine.

## What it does

- **Website health diagnostics** — runs a battery of checks against an authorized URL: DNS, TLS, redirects, HTTP availability, security headers, cookies, HTML quality, performance budgets, robots/sitemap, and common sensitive paths.
- **AI root-cause analysis** — every run produces deterministic findings and rule-based root causes. If an LLM provider is configured, a second pass enriches the report using a strict, validated JSON schema. The deterministic report never depends on the LLM.
- **Authorized monitoring** — HTTP uptime/latency monitors with state transitions and incidents, plus a push-based server agent for CPU, memory, disk, load, and uptime metrics.
- **LLM provider observability** — ingest request telemetry from your own applications, track latency, error rate, token usage, and cost, and health-check OpenAI-compatible providers. Diagnostics' own AI calls are recorded in the same ledger.
- **Interactive dashboard** — a real React application backed by the API (no static mock screens).
- **Multi-tenant security** — JWT access tokens, rotating refresh tokens, Argon2id password hashing, org roles, audit logs, encrypted provider keys, hashed agent/ingest keys, and SSRF-safe URL fetching.

## Screenshots

The screenshots below show the operator console screens for account setup, target onboarding, diagnostics, monitoring, server agents, and LLM observability.

### Authentication and workspace setup

#### Sign in

![Sign-in screen for AI Infrastructure Doctor](<screenshots/signin.png>)

The sign-in screen for an existing operations workspace.

#### Create a workspace

![Create your workspace account form](<screenshots/Account Creation.png>)

The account-creation form for the first workspace owner.

### Operations overview

![Operations overview dashboard](<screenshots/Dashboard.png>)

The Overview page summarizes fleet score, targets, open incidents, active agents, and 24-hour LLM error rate, with attention and telemetry panels.

### Targets and authorization

#### Create a project

![Create project dialog](<screenshots/Create project.png>)

The project dialog groups related targets, monitors, and diagnostics.

#### Add an authorized target

![Add an authorized target dialog](<screenshots/Add target.png>)

The target dialog captures the project, target name, URL, and the required ownership or authorization attestation.

#### Target inventory

![Targets inventory with projects, diagnostics, monitors, and authorization status](<screenshots/target Dashboard.png>)

The Targets page lists targets with project counts, latest diagnostic scores, monitor state, and authorization status.

### Target diagnostics

#### Target details and selected run

![Target detail page with diagnostic score, root causes, and monitor settings](<screenshots/target details and error dashboard.png>)

The target detail page shows authorization and monitoring state, the selected diagnostic run and score, root causes, and monitor configuration.

#### Diagnostic check details

![Diagnostic check details with security-header evidence and check statuses](<screenshots/Check.png>)

The check view shows individual pass, fail, and warn statuses for performance, security headers, cookies, redirects, sensitive paths, and content quality.

### Monitoring

![Monitors and incidents page](<screenshots/Monitor page.png>)

The Monitors & incidents page shows monitor status totals, the monitored target with its latest latency and check history, and the open-incident panel.

### Server agents

![Agents page with agent inventory and metric history](<screenshots/Agent page.png>)

The Agents page shows the push-only agent inventory, status badges, and the metric-history panel.

### LLM observability

![LLM telemetry page with usage, latency, cost, and provider analytics](<screenshots/LLM observablity.png>)

The LLM telemetry page shows 24-hour request, error-rate, p95 latency, and estimated-cost summaries alongside provider analytics and provider management.

## Stack

| Layer | Technology |
| --- | --- |
| API | Python 3.12+, FastAPI, SQLAlchemy 2 (async), Pydantic v2 |
| Database | PostgreSQL 17 (asyncpg), Alembic migrations |
| Workers | Two async Python processes (diagnostics; monitors + retention) |
| Frontend | React 19, TypeScript, Vite, TanStack Query, React Router |
| Agent | Python + psutil, push-only outbound HTTPS |
| Tests | pytest, pytest-asyncio, httpx ASGI transport, isolated PostgreSQL test database |
| Deployment | Docker Compose (PostgreSQL, migration job, API, two workers, nginx-served SPA) |

## Repository layout

```
backend/                 FastAPI application, workers, migrations, tests
  app/api/               HTTP routers and dependencies
  app/core/              configuration, auth, crypto, rate limiting
  app/db/                SQLAlchemy models and session management
  app/schemas/           request/response models
  app/services/          SSRF-safe fetcher, diagnostics, AI, monitoring, observability
  app/workers/           diagnostics and monitoring worker entrypoints
  alembic/               database migrations
  tests/                 unit and integration tests
  Dockerfile             API/worker/migration image
frontend/                React + TypeScript dashboard
  Dockerfile             Vite build + nginx runtime image
agent/                   server monitoring agent
docs/                    architecture and security documentation
deploy/                  nginx and browser security-header configuration
docker-compose.yml       production-shaped local deployment
.dockerignore            keeps both image contexts small
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design and [docs/SECURITY.md](docs/SECURITY.md) for the threat model.

## Development environment (verified)

Measured on the machine this project was built on:

| Item | Value |
| --- | --- |
| OS | Windows 11 Home, 10.0.26300, x64 |
| CPU / RAM | Intel i3-1115G4, 4 logical cores / 8 GB |
| Python | 3.14.10 (venv at `.venv`) |
| Node / npm | 26.13.1 / 11.20.0 |
| PostgreSQL | 17.12, isolated cluster on `127.0.0.1:55432` |
| Docker / Git | **Not installed** — Docker build and git operations are unverified |

Windows Defender Controlled Folder Access blocks writes inside `Documents`, so the project lives at `C:\Users\user\ai-infrastructure-doctor`.

## Local setup (Windows / PowerShell)

Prerequisites: Python 3.12+, Node 20+, PostgreSQL 16+.

```powershell
# 1. Database (example uses the isolated dev cluster from this machine)
$env:PGPATH = 'C:\Program Files\PostgreSQL\17\bin'
& "$env:PGPATH\pg_ctl.exe" -D .\.pgdata -l .\.pgdata\server.log `
  -o '-p 55432 -c listen_addresses=127.0.0.1' start
& "$env:PGPATH\createdb.exe" -h 127.0.0.1 -p 55432 -U postgres ai_infra_doctor
& "$env:PGPATH\createdb.exe" -h 127.0.0.1 -p 55432 -U postgres ai_infra_doctor_test

# 2. Backend (from the repository root)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".\backend[dev]"   # dev extras include pytest
Copy-Item .env.example .env
# Edit .env: point DATABASE_URL at your PostgreSQL instance and set
# JWT_SECRET / SECRET_ENCRYPTION_KEY so sessions survive a restart.
cd backend
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# 3. Diagnostics worker (separate terminal, repository root)
.\.venv\Scripts\Activate.ps1
cd backend
python -m app.workers.diagnostics
# Add --once to drain the current queue and exit.

# 4. Monitoring worker (separate terminal, repository root)
.\.venv\Scripts\Activate.ps1
cd backend
python -m app.workers.monitoring
# Runs due HTTP monitors and the retention loop. Add --once for a single pass.

# 5. Frontend (separate terminal, repository root)
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`, register an account, create a project and target, tick the authorization box, then run a diagnostic. Keep `FRONTEND_ORIGIN` set to the exact browser origin (`http://localhost:5173` in development); the refresh-cookie origin check is strict.

Both workers use `SELECT ... FOR UPDATE SKIP LOCKED`, so you can run more than one copy of each if needed.

### Generate secrets

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"        # JWT_SECRET
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # SECRET_ENCRYPTION_KEY
```

## Testing

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest -q
```

The suite expects a reachable PostgreSQL test database (default `postgresql+asyncpg://postgres@127.0.0.1:55432/ai_infra_doctor_test`; override with `TEST_DATABASE_URL`). It creates and drops its own schema. Tests that require outbound internet are opt-in via `RUN_NETWORK_TESTS=1`.

Latest recorded backend result on the build machine: **127 passed, 1 skipped**, with **84% statement coverage** (`pytest --cov=app --cov-report=term`). The skipped test is the opt-in live HTTPS check. The frontend `npm run typecheck` and `npm run build` both pass strict TypeScript compilation. There are still no frontend unit/component tests; that remains Phase 2 work.

### Phase 0 + Phase 1 regression coverage

The added tests cover:

- Production configuration guards: wildcard/empty `ALLOWED_HOSTS`, `DOCS_ENABLED=true`, invalid `TRUSTED_PROXY_IPS` CIDRs, and startup-normalized trusted networks (`tests/test_config.py`).
- Client-IP resolution: spoofed left-hand `X-Forwarded-For` values, right-to-left trusted-proxy walking, IPv4/IPv6 normalization, and IPv4-mapped addresses (`tests/test_client_ip.py`).
- Diagnostics: cookie parsing from real final and redirect `Set-Cookie` headers with values redacted, duplicate cookie names, CSP directive parsing and finding promotion, critical grade caps, content/redirect/robots findings, and availability max-vs-p95 labeling (`tests/test_checks.py`).
- AI and engine integration: AI root causes are labeled `potential` with `source="ai"`; deterministic causes always carry `confirmed`/`potential` (`tests/test_ai.py`, `tests/test_engine.py`).
- Authentication: registration and explicit login stamp `last_login_at` in UTC; valid login, invalid password, unknown email, refresh rotation, refresh-token reuse rejection, logout revocation, and refresh-cookie attributes are covered (`tests/test_auth.py`).
- Cookie configuration: production requires `COOKIE_SECURE=true` and an HTTPS `FRONTEND_ORIGIN` (`tests/test_config.py`).

## Diagnostic scoring and evidence

Phase 0 and Phase 1 changes (no production data was modified or rescored):

- **Critical findings cap the grade.** Any `critical` finding caps the overall score at `59/100` (grade `F`) with an explanatory summary, so an exposed `.env` or `.git` file cannot be averaged away by healthy checks.
- **Check status matches findings.** A critical finding always forces the check to `fail`; a medium or high finding promotes a `pass` to `warn`.
- **Root causes distinguish certainty.** Deterministic causes are labeled `confirmed` when confidence is at least `0.9`, otherwise `potential`. Causes produced by the LLM are always `potential` and tagged `source="ai"`. The Target Detail Overview and AI tabs show these badges with explanatory text.
- **Cookie findings are based on real response headers.** The check parses `Set-Cookie` headers from the final response and from each redirect hop. It preserves duplicate names and redirect-hop cookies, records parsed attributes plus `value_length` and a redacted raw string, and never persists cookie values. Session-like cookies missing `HttpOnly` are escalated.
- **Richer security-header evidence.** CSP is parsed into directives; missing or overly permissive script/object policies are reported. CSP evidence stores up to 8192 characters, Permissions-Policy up to 1024, and missing HSTS/COOP now produce findings.
- **More honest check details.** 2–4 second responses, short titles, missing `lang`, long redirect chains, missing/invalid robots or sitemap content produce findings. Availability details report `max_ms`/`min_ms` and note that with fewer than 20 samples the p95 value equals the observed maximum.
- **Trusted proxy handling lives in the app.** `X-Forwarded-For` is read only when the immediate peer is in `TRUSTED_PROXY_IPS`, walking the chain right-to-left so spoofed left-hand values cannot override the real client. Uvicorn's wildcard `--proxy-headers` trust was removed from Compose; Compose instead pins the shared network to `172.30.0.0/24` and sets `TRUSTED_PROXY_IPS` to that subnet.
- **Production startup guards.** Production now fails fast on wildcard/empty `ALLOWED_HOSTS`, `DOCS_ENABLED=true`, and invalid `TRUSTED_PROXY_IPS` CIDRs (in addition to the existing secret, HTTPS origin, cookie, and SSRF checks).

## Authentication and cookie security

- **Login timestamps.** Successful registration auto-login and successful `POST /api/v1/auth/login` both set `users.last_login_at` using timezone-aware UTC timestamps. Registration additionally continues to create the user, organization, `owner` membership, audit entries, and initial refresh token in one transaction.
- **Access tokens.** Short-lived JWTs (15 minutes by default) are signed with `JWT_SECRET`, returned in the login/register response, and held only in frontend memory. They are not stored in PostgreSQL or browser storage.
- **Refresh tokens.** The raw token is delivered in the `aid_refresh` cookie and is never stored in the database. Only its SHA-256 hash, family ID, expiry, revocation/replacement metadata, user agent, and IP address are stored in `refresh_tokens`. Refreshing rotates the token; reuse of a rotated/revoked token revokes the whole family.
- **Cookie attributes.** The refresh cookie is `HttpOnly`, `SameSite=Lax`, scoped to `Path=/api/v1/auth`, and marked `Secure` when `COOKIE_SECURE=true`. `COOKIE_SECURE=false` is supported only for local HTTP development.
- **Production guard.** Production startup fails unless `COOKIE_SECURE=true` and `FRONTEND_ORIGIN` uses `https://`. This is enforced in `backend/app/core/config.py` and covered by tests.

## Docker deployment

> **Not verified.** Docker is not installed on the build machine. The images were not built and `docker compose up` was not executed. The Compose file parses as YAML and uses standard images, but treat the stack as untested until it is built in a Docker-capable environment.

The Compose stack contains six services:

| Service | Role |
| --- | --- |
| `db` | PostgreSQL 17, internal-only, with a `pg_isready` health check and a named volume |
| `migrate` | One-shot `alembic upgrade head`; API and workers start only after it succeeds |
| `api` | FastAPI on port 8000, bound to host loopback for debugging |
| `diagnostics-worker` | Claims and executes queued diagnostic runs |
| `monitoring-worker` | Runs due HTTP monitors, state transitions, and the retention loop |
| `web` | nginx serving the built SPA and reverse-proxying `/api`, `/health/live`, `/health/ready` |

All backend services use the same image (`backend/Dockerfile`) and differ only in their command. PostgreSQL is never published to the host.

### Local stack

```bash
cp .env.example .env   # PowerShell: Copy-Item .env.example .env
# Edit .env before starting:
#   POSTGRES_PASSWORD  - URL-encode reserved characters if present
#   JWT_SECRET         - 32+ characters
#   SECRET_ENCRYPTION_KEY - valid Fernet key
#   PUBLIC_ORIGIN      - exact browser origin, e.g. http://localhost:8088
#   COOKIE_SECURE      - false for plain-HTTP local use
docker compose up --build
```

Open `http://localhost:8088`. The API is also reachable at `http://127.0.0.1:8000` for debugging, with OpenAPI docs at `http://127.0.0.1:8000/docs` when `DOCS_ENABLED=true`.

`PUBLIC_ORIGIN` is a Compose-only variable that is passed to the API as `FRONTEND_ORIGIN`. It must match the browser origin exactly; otherwise login/refresh requests are rejected by the origin check. The default `WEB_PORT` and `API_PORT` are 8088 and 8000.

To apply a new migration without rebuilding everything:

```bash
docker compose run --rm migrate
```

### Production requirements

- Set `ENVIRONMENT=production`. Startup fails unless `PUBLIC_ORIGIN` (and therefore `FRONTEND_ORIGIN`) is `https://...`, `COOKIE_SECURE=true`, `JWT_SECRET` is at least 32 characters, `SECRET_ENCRYPTION_KEY` is a valid Fernet key, the private-network/private-LLM switches are `false`, `ALLOWED_HOSTS` lists explicit hostnames (not `*` or empty), `DOCS_ENABLED=false`, and `TRUSTED_PROXY_IPS` contains only valid CIDRs.
- Terminate TLS in front of `web` or at an upstream load balancer, do not expose port 8088 directly to the public internet without TLS, and remove the API loopback port mapping if the API should only be reachable through nginx.
- Set `DOCS_ENABLED=false`, a strong URL-encoded `POSTGRES_PASSWORD`, and `ALLOWED_HOSTS` to the deployment hostname. Set `TRUSTED_PROXY_IPS` to the actual proxy subnet(s); leave it empty when the API is reached directly.
- Back up the `db_data` volume. The stack does not include a backup service.
- Rate limiting is in-process and therefore per API replica; a shared limiter is required before scaling the API horizontally.
- The agent can report to the public HTTPS origin. See the agent header in [agent/aid_agent.py](agent/aid_agent.py) for its environment variables and one-sample test mode.

## Configuration

All settings are environment variables; see [.env.example](.env.example). Settings that matter most:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Async SQLAlchemy URL (`postgresql+asyncpg://...`) |
| `JWT_SECRET` | Access-token signing key, 32+ characters |
| `SECRET_ENCRYPTION_KEY` | Fernet key for provider API keys at rest |
| `FRONTEND_ORIGIN` | Allowed CORS origin and cookie/CSRF origin; must match the browser origin exactly |
| `PUBLIC_ORIGIN` | Compose-only convenience variable mapped to `FRONTEND_ORIGIN` |
| `COOKIE_SECURE` | Marks the refresh cookie `Secure`; required `true` in production |
| `ALLOWED_HOSTS` | Comma-separated trusted `Host` values; defaults to `*` in development, must be explicit in production |
| `DOCS_ENABLED` | FastAPI docs UI; must be `false` in production |
| `TRUSTED_PROXY_IPS` | Comma-separated proxy CIDRs whose `X-Forwarded-For` is trusted; empty by default (Compose sets `172.30.0.0/24`) |
| `SSRF_ALLOWED_PORTS` | Ports diagnostics may connect to (default `80,443`) |
| `SSRF_ALLOW_PRIVATE_NETWORKS` | Test-only switch; must stay `false` in production |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | Server-side fallback OpenAI-compatible provider for AI analysis (optional) |
| `LLM_PRICING_JSON` | Operator-supplied price table for cost estimates; no cost is invented without it |
| `ACCESS_TOKEN_TTL_MINUTES` | Access token lifetime (default 15) |
| `REFRESH_TOKEN_TTL_DAYS` | Refresh token lifetime (default 30) |

## Honest limitations

- Docker deployment files are **not build-verified** on this machine; no image was built or started.
- The repository is not initialized with Git on this machine because Git is not installed.
- Monitoring is single-region; there is no multi-region probe network.
- Rate limiting is in-process, so it is per-API-instance. A Redis-backed limiter is required for multi-replica deployments.
- LLM cost figures are estimates using operator-supplied pricing. Unknown models report `null`, not a guessed cost.
- The server agent is read-only and push-based; it does not accept inbound connections or run remote commands.
- Sensitive-path checks send `GET` requests to a small fixed list of well-known paths and read a capped response body to confirm content signatures; they run only after the operator confirms authorization for the target. They are not a `HEAD`-only probe.
- The Phase 0/1 scoring changes apply to new diagnostic runs. Historical runs stored in the database were not retroactively rescored or modified.
- Existing accounts were not backfilled or modified: `last_login_at` is stamped for new registrations and future successful logins, but accounts created before this change may still show `NULL` until their next login.
- Frontend automated tests are still absent; verification is limited to strict TypeScript typecheck/build and the earlier manual browser smoke test.
- No email delivery is configured; password reset/invitations are not implemented.

## License

Proprietary. © Mohitunii. All rights reserved.
