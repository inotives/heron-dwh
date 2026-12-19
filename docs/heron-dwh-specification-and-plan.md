# Heron DWH — Project Specification & Phased Execution Plan

> **Document Role:** Living canonical architecture specification and phased execution tracker for `heron-dwh`. Update the Phase Tracker and phase notes as each phase is designed, implemented, and verified.
>
> **Initial Draft Reference:** [financial-mcp-data-warehouse-specification-plan.md](financial-mcp-data-warehouse-specification-plan.md) (preserved as initial reference; Section 7 starter snippets are non-binding and must be adapted to current context during implementation).

---

## 1. Executive Summary & Core Architectural Tenets

**Heron DWH** is a containerized, multi-source financial data warehouse and analytics platform built on **PostgreSQL 17**, **dbt**, **Python 3.14 (`uv`)**, **FastAPI**, **FastMCP**, and **Next.js / TypeScript / D3.js**. It ingests market feeds from heterogeneous sources, transforms them through a strict 4-tier warehouse pipeline (`raw` $\rightarrow$ `staging` $\rightarrow$ `intermediate` $\rightarrow$ `mart`), enforces role-based access control at both the application and database layers, and serves unified domain data to a D3.js web workbench and AI agents via the Model Context Protocol (MCP).

### Core Tenets

1. **Hybrid Source-to-Domain Architecture:** Ingestion and staging remain strictly isolated per vendor (`src/sources/<vendor>/`), then converge into unified business domains (`src/domains/<domain>/`) at the intermediate/mart, REST API, and MCP layers.
2. **DB-Backed Asset & Entity Resolution Registry:** Tracked assets and vendor symbol mappings live in a PostgreSQL registry managed via API/UI and consumed dynamically by connectors and dbt intermediate models.
3. **Ephemeral Job Execution via Socket Proxy:** Scheduled, manual, and DAG-triggered ETL/dbt jobs run inside short-lived Docker containers spawned through a restricted `docker-socket-proxy` so heavy workloads never starve the core API/MCP server.
4. **Dual-Layer RBAC (App + Postgres):**
   * **Application RBAC:** `super_admin`, `data_engineer`, and `data_analyst` enforced via `Authorization: Bearer <token>` across REST, Web UI, and `/mcp`.
   * **Database RBAC:** Least-privilege separation between `migrator` (schema owner, migrations only), `app_writer` (auth, registry, audit), `ingest_writer` (raw ingestion workers), `dbt_transformer` (warehouse builds), and `mcp_reader` (read-only on `mart.*`).
5. **Market Data First, Extensible by Design:** V1 delivers end-to-end Market Data & Asset Analytics (`coingecko`, `yahoo_finance`) and extensible local auth (`users` + `auth_accounts`), leaving clean extension seams for Trades/Portfolio PnL and OIDC/OAuth SSO in later phases.

---

## 2. Locked Architectural Decisions

| ID | Area | Decision | Rationale |
| :--- | :--- | :--- | :--- |
| **D1** | **Draft Snippets** | Initial draft Section 7 code is non-binding reference only. | Implementers verify exact SQL/configs (e.g., Postgres `FOR ROLE` grants, dbt `generate_schema_name`) in live context. |
| **D2** | **V1 Data Scope** | Focus v1 on Market Data & Asset Analytics (`coingecko`, `yahoo_finance`); defer Trades & Portfolio PnL to Phase 6. | Delivers a complete, real cross-source pipeline without inventing synthetic portfolio data prematurely. |
| **D3** | **Entity Resolution** | Use a DB-backed Tracked Asset & Vendor Mapping Registry (seeded with `BTC`, `ETH`, `AAPL`, `SPY`). | Allows dynamic asset onboarding via UI/API without code edits or redeploys. |
| **D4** | **Worker Lifecycle** | `auto_remove=False` + real-time log streaming to `audit` + dbt `run_results.json` capture + explicit `container.remove()` in `finally:`. | Prevents log loss on container exit and powers the Source Admin log viewer and failure debugging. |
| **D5** | **Orphan & DAG Safety** | Docker labels (`heron.managed`, `heron.job_run_id`) + startup orphan reconciliation + coalescing DAG queue backed by `pg_advisory_lock`. | Prevents stuck `RUNNING` jobs after restarts and avoids silently skipping dbt refreshes on concurrent ingestions. |
| **D6** | **Dev Ergonomics** | Optional `DEV_WORKSPACE_PATH` bind-mount for worker code/dbt in dev; immutable baked image in prod/CI. | Avoids rebuilding the Docker image after every connector or dbt SQL edit during local development. |
| **D7** | **Docker Socket** | Connect `docker-py` to `tecnativa/docker-socket-proxy` via `DOCKER_HOST` instead of mounting `/var/run/docker.sock` directly into `backend`. | Limits Docker daemon API surface exposed to the backend container with zero Python code changes. |
| **D8** | **Backend Pools & Topology** | Two explicit async SQLAlchemy engines (`mcp_reader` read-only + `app_writer`) inside `backend`, pinned to `uvicorn --workers 1` with startup coordinator lock. | Enforces schema read/write boundaries in code and prevents duplicate `APScheduler` triggers or split-brain DAG queues. |
| **D9** | **Auth & Extensible RBAC** | Early-phase Bearer token auth (`email` + `password`) with `users` + `auth_accounts` schema (OIDC/OAuth-ready) and 3 roles (`super_admin`, `data_engineer`, `data_analyst`). | Auth touches DB schema, API guards, `/mcp`, and UI navigation—establishing it early avoids rework across every later phase. |
| **D10** | **Repo & UI Networking** | Scaffold directly at `heron-dwh/` root (Compose project `heron`, backend/worker image `heron-backend:latest`); Next.js reaches the backend only server-side via `INTERNAL_API_URL` (`http://backend:8000`); the browser calls same-origin Next.js routes (D20), so no `NEXT_PUBLIC_API_URL` is needed. | Keeps workspace flat and gives SSR and browser requests one backend path in Docker Compose. |
| **D11** | **Worker Launch Allowlist** | The orchestrator builds every worker container from a single fixed launch template: image must equal `WORKER_IMAGE_NAME`, `privileged=False`, `cap_drop=["ALL"]`, `security_opt=["no-new-privileges"]`, non-root user, networks per D18, memory/CPU/pids limits, no host mounts except `DEV_WORKSPACE_PATH` (dev only). Callers pass only a job type + arguments, never raw Docker kwargs. | `docker-socket-proxy` with `CONTAINERS` + `POST=1` still permits privileged/host-mounted container creation, so the proxy alone is not a security boundary. The allowlist is the real guard; residual risk (backend compromise can still launch the worker image) is documented and accepted. |
| **D12** | **Personal Access Tokens** | Add hashed, revocable Personal Access Tokens (`auth.personal_access_tokens`) in Phase 1, accepted as `Authorization: Bearer` on REST and `/mcp`. Login JWTs stay short-lived (default 60 min). | Long-running MCP clients (Claude Desktop, Cursor) need durable credentials that can be individually revoked without rotating the JWT signing key. |
| **D13** | **Yahoo Finance Source** | `yahoo_finance` connector uses the `yfinance` library behind the `BaseSource` contract and is treated as **best-effort / non-production**: rate-limited, retried with backoff, and its failure never blocks CoinGecko ingestion or downstream dbt builds. Connector stays swappable for a licensed vendor. | Yahoo has no official API; unofficial access can break or be throttled without notice and carries terms-of-use risk. |
| **D14** | **Job Log Storage** | Streamed worker logs go to a dedicated `audit.job_logs` table (one row per line/chunk, ordered by `seq`); `audit.job_runs` holds only lifecycle, exit code, container info, and JSONB metadata (incl. dbt `run_results.json` summary). | Avoids rewriting a growing row on every flush, supports incremental tailing (`?after_seq=`), and allows independent log retention. |
| **D15** | **Secrets via Environment** | No credentials are hard-coded in `init-roles.sql`, Compose, or code. Postgres role passwords, JWT signing secret, and seed user credentials come from a git-ignored `.env`; a committed `.env.example` documents every variable with placeholder values. The backend refuses to start if a required secret is missing, empty, or still a `.env.example` placeholder. | Prevents leaking secrets into git and keeps dev/prod configuration identical in shape. |
| **D16** | **Health Endpoints** | `GET /api/v1/health` is unauthenticated liveness returning only `{"status": "ok" \| "degraded"}`: HTTP `200` for `ok`, `503` for `degraded`, so Docker healthchecks fail when a pool is down. Per-pool/DB/Docker-proxy detail lives at `GET /api/v1/health/details`, restricted to `data_engineer`+ from Phase 1 on. | Keeps container healthchecks simple without exposing internal topology to unauthenticated callers. |
| **D17** | **Ingestion Worker Role** | Ingestion workers connect as a dedicated `ingest_writer` role: `INSERT` (and `SELECT` for idempotency checks) on `raw.*`, `SELECT` on `config.*`, nothing else. Workers report their `IngestionResult` as a final JSON line on stdout; the orchestrator (backend, `app_writer`) writes all `audit.*` rows. `app_writer` no longer has any privilege on `raw`. | Ingestion workers run third-party code (`yfinance`) on untrusted vendor data. Giving them `app_writer` would let a compromised worker rewrite `auth.*` and escalate to `super_admin`. |
| **D18** | **Network Segmentation** | Four Compose networks: `heron_docker` (internal: `backend` + `docker-proxy` only), `heron_data` (internal: `db`, `backend`, all workers), `heron_egress` (bridge with internet: ingestion workers only), `heron_edge` (bridge with published ports: `backend`, `frontend`). dbt workers join only `heron_data`. No worker ever joins `heron_docker` or uses the host network. | Ingestion workers need internet egress to reach vendors; dbt workers do not. No worker may reach `docker-proxy`, or a compromised worker could launch containers. |
| **D19** | **Migration Role & Grant Lifecycle** | A `migrator` role owns the `auth`, `config`, `audit`, and `raw` schemas and runs `alembic upgrade head` in a one-shot Compose service (`migrate`) that `backend` waits on (`service_completed_successfully`). The runtime `backend` never holds `migrator` credentials. `init-roles.sql` runs only on first volume init, so later changes go through: Alembic migrations for grants on `migrator`-owned objects; dbt `grants` config for `staging`/`intermediate`/`mart` objects; an idempotent, re-runnable role bootstrap script (superuser) for creating roles or changing role attributes. | `app_writer` cannot create schemas or issue cross-role default privileges, and editing `init-roles.sql` never reaches an existing database. |
| **D20** | **Browser Auth via Next.js (BFF)** | The browser never holds a token. Next.js handles login server-side, stores the JWT in an `httpOnly`, `Secure`, `SameSite=Lax` cookie, and forwards it as `Authorization: Bearer` to `INTERNAL_API_URL` from server components and a same-origin route-handler proxy. Mutating proxy requests require a same-origin `Origin` check (CSRF). The backend, `/mcp`, and PATs stay Bearer-only. | Tokens in `localStorage` are exposed to XSS, and SSR cannot read `localStorage`. The cookie lives only between browser and Next.js; the backend contract is unchanged. |
| **D21** | **Login Sessions & Revocation** | The login JWT is HS256, signed with `JWT_SECRET_KEY` (at least 32 characters), with a fixed TTL from `JWT_TTL_MINUTES` (default 60, range 1–1440) and no refresh or sliding session. `auth.users.sessions_valid_after` (nullable `timestamptz`) revokes login sessions: the verifier rejects a JWT whose `iat` is earlier, compared in whole seconds. A self password change, an admin password reset, and a deactivation set it to now. Logout only clears the browser cookie. PATs are not affected by `sessions_valid_after`. | Gives a server-side way to end stolen or stale login sessions without a token store. Whole-second comparison keeps the fresh JWT from a password change valid; the accepted cost is that a JWT issued in the same second, before the change, also stays valid. |
| **D22** | **PAT Format, Expiry & Admin Revocation** | A PAT is `heron_pat_<43-char base64url of 32 random bytes>`. `token_prefix` is the 8 characters after `heron_pat_` (not unique; lookup may return several rows, each compared in constant time); `token_hash` is the unsalted SHA-256 of the full token (unique). `POST /api/v1/auth/tokens` takes `expires_in_days` 1–365, default 90, or an explicit `null` for a PAT that never expires (any role; amended in Phase 5a, BL-0024); a never-expiring PAT stays valid until it is revoked or its user is turned off. `last_used_at` is written at most once per minute. Revocation sets `revoked_at` and never deletes the row. `super_admin` lists and revokes any user's PATs through `GET /api/v1/admin/users/{id}/tokens` and `DELETE /api/v1/admin/users/{id}/tokens/{token_id}`. | The literal `heron_pat_` prefix is the same for every token, so the lookup prefix must come after it. A 256-bit random token needs no salt. The default 90-day expiry bounds the damage of a forgotten token; a never-expiring PAT is an explicit choice the UI warns about, and revocation and turning a user off still end it. |
| **D23** | **Password Change, Reset & Policy** | Passwords need 12 to 128 characters and have no composition rules; the same rule applies to seed passwords. `POST /api/v1/auth/password` (current and new password) ends the caller's login sessions (D21) and returns a fresh JWT; a wrong current password gets `400` and counts in the login limiter (D26), so a locked email also blocks password change. `super_admin` resets a password through `PATCH /api/v1/admin/users/{id}` (`password`); a reset of one's own password ends that session too and returns no new token. Existing PATs stay valid after both. `422` responses carry only `loc`, `msg` and `type`, never the rejected input. | Length is the policy that matters for argon2-hashed passwords; the 128-character bound keeps huge inputs away from argon2. Echoing input in `422` bodies could leak a password. |
| **D24** | **Login Session Only for Credential Management & Admin Writes** | `POST /api/v1/auth/tokens`, `DELETE /api/v1/auth/tokens/{token_id}`, `POST /api/v1/auth/password` and `PATCH /api/v1/auth/me` (added in Phase 5a) accept only a login JWT; a PAT gets `403` (`login session required`). The `super_admin` writes `POST /api/v1/admin/users`, `PATCH /api/v1/admin/users/{id}` and `DELETE /api/v1/admin/users/{id}/tokens/{token_id}` also accept only a login JWT. On these admin routes the role check runs first (`403 forbidden` for a lower role), then the login-session check (`403 login session required` for a PAT); a missing or invalid credential gets `401` before both. All checks run before body schema validation and before the endpoint writes anything; only a body that is not valid JSON gets `422` first. The Bearer verifier may still update the PAT's `last_used_at` (D22) before the `403`. PATs keep working on every other endpoint they are allowed to call, including `/mcp` and the admin reads (`GET /api/v1/admin/users`, `GET /api/v1/admin/users/{id}/tokens`). | A leaked PAT could otherwise mint a new 365-day PAT that survives revoking the leaked one, revoke the user's other PATs, or change the password. A leaked `super_admin` PAT could otherwise reset any password or create a `super_admin` and then log in. |
| **D25** | **Last Active super_admin Guard** | `PATCH /api/v1/admin/users/{id}` returns `409` for any change that would leave no active `super_admin`, including self-demotion and self-deactivation. The guard and the update run in one transaction that first locks every active `super_admin` row (`SELECT ... FOR UPDATE`, in id order). There is no user delete endpoint; deactivation (`is_active=false`) removes access. | Prevents a lock-out from user administration. The row lock stops two concurrent requests from both passing the check. |
| **D26** | **Login Rate Limit** | An in-process limiter on `POST /api/v1/auth/login` counts failed password checks per normalized email: after 10 failures within 15 minutes, every attempt for that email gets `429` until the oldest failure is 15 minutes old. A success clears the count. It relies on the single backend worker (D8), resets on restart, and tracks at most 10,000 emails (expired entries evicted first, then unlocked ones). Failures stay a generic `401 invalid credentials`; unknown or malformed emails, wrong passwords and inactive users get the same answer. Every attempt that is not locked runs one argon2 check: against the stored hash, or against a dummy hash when the email is unknown or malformed or the user has no `local` account. | Every browser login reaches the backend from the Next.js container, so the client IP is not available without trusted-proxy logic. Accepted risk: anyone who knows an email can block its password login for 15 minutes; existing sessions and PATs keep working. |
| **D27** | **Email Normalization & Immutability** | Emails are trimmed and lowercased before storage, lookup, seeding and rate limiting, and must be printable ASCII without spaces, with one `@` and at most 254 characters. The backend (`normalize_email`) enforces these rules. The database `CHECK` (`email = lower(btrim(email))`) enforces only the trimmed, lowercase form; uniqueness is on the normalized value. For `provider='local'`, `provider_subject` is the normalized email. Emails are immutable in Phase 1: `PATCH /api/v1/admin/users/{id}` changes only `display_name`, `role`, `is_active` and `password`. | ASCII keeps Python's `lower()` equal to the database `lower()` in the `CHECK`. Immutability avoids keeping `auth.users.email` and `auth_accounts.provider_subject` in sync. |
| **D28** | **Per-Request User Resolution & MCP Sessions** | Every authenticated request, on REST and `/mcp`, loads the user from `auth.users` through the `app_writer` pool and uses the current `is_active` and `role`; the JWT `role` claim is informational only, so demotion and deactivation take effect at once. `/mcp` re-authenticates every request and returns `401` with `WWW-Authenticate: Bearer` before FastMCP sees it. Each MCP session is bound to the `auth.users` id that opened it; another user's session id gets `404`. MCP session ids are redacted from backend logs. | `mcp_reader` has no access to `auth` (D8), so credential checks use `app_writer`; domain reads stay on `mcp_reader`. Binding sessions to the user stops one credential from using another user's session. |
| **D29** | **Ingestion Window & Raw Grain** | Every ingestion run fetches a trailing window: `INGEST_LOOKBACK_DAYS` (default 30, range 1–365), or `days` 1–365 on a manual trigger. Each `yahoo_finance` run appends one `raw` row per active asset: `batch_id` (the job run id), `asset_id`, `external_id`, `request_params`, the full vendor `payload` (JSONB) and `ingested_at`, with `UNIQUE (batch_id, asset_id)`. Since Phase 3 a `coingecko` run fetches two catalogues instead, one row each per run, and ignores the window (D45); `raw.coingecko_market_chart` is kept but no longer written. Raw tables have no foreign key to `config`. NUL characters in vendor text are removed and lone surrogates replaced before storage, and counted per asset. | Overlapping windows let a later run fill a gap left by a failed one; dbt deduplicates. One row per asset per run keeps the landing zone append-only and replayable. |
| **D30** | **Ingestion Schedule & Log Retention** | One daily UTC cron per source: `INGEST_SCHEDULE_COINGECKO` (default `0 1 * * *`) and `INGEST_SCHEDULE_YAHOO_FINANCE` (default `15 1 * * *`), active only with `INGEST_SCHEDULE_ENABLED=true` (default `false`). The scheduler itself always runs, for a daily job-log prune at 00:30 UTC that deletes `audit.job_logs` rows older than `JOB_LOG_RETENTION_DAYS` (default 30, range 1–3650) and keeps `audit.job_runs`. Both act only while the backend holds the coordinator lock. A scheduled run is skipped and logged, never queued, when Docker is unavailable, the source has no active mapping, or the source already has an active job. | Dev and test stacks never call vendors unless asked. Skipping instead of queueing keeps one clear daily attempt per source. |
| **D31** | **Overlap & All-or-Nothing Runs** | A source has at most one `PENDING` or `RUNNING` job, enforced by a partial unique index on `audit.job_runs`. A manual trigger in that case, or for a `yahoo_finance` run with no active mapping (asset and mapping both active), gets `409` and starts no container; a `coingecko` run needs no mapping (D45). A worker fetches and validates every active asset first and stops at the first asset that fails after its retries; it then inserts all rows in one transaction, so a failed run writes no `raw` rows. This applies to both sources, including best-effort Yahoo (D13). A worker that finds zero assets ends `SUCCESS` with 0 rows. | Partial batches are hard to reason about downstream; the trailing window (D29) recovers the gap on the next run. |
| **D32** | **Worker Contract & Job Outcomes** | `python -m src.worker ingest` (the dbt command is D40) reads `DB_HOST`, `DB_PORT`, `DB_NAME`, `INGEST_WRITER_PASSWORD`, `HERON_JOB_RUN_ID`, `HERON_SOURCE`, `HERON_LOOKBACK_DAYS` (and for `coingecko` only `COINGECKO_API_KEY`, plus the test-only URL pair of D36). Logs go to stderr, only from project loggers; the last stdout line is one JSON object with `"heron_result": 1` (status, window, per-asset counts, or per-catalogue row counts for `coingecko` (D45), and fixed error codes, never vendor error text); exit `0` means success, `1` failure. Job lifecycle: `PENDING` → `RUNNING` → `SUCCESS` or `FAILED`. `SUCCESS` needs exit `0` and a valid success result. `FAILED` carries one `failure_reason`: `worker_failed` (non-zero exit with a valid result), `invalid_result` (no valid result line, or exit `0` with a failed result), `timeout` (`JOB_TIMEOUT_SECONDS`, default 900, range 60–86400), `launch_failed`, or `orchestrator_restarted_or_container_lost`. The parsed result, reduced to its known fields, goes into `audit.job_runs.metadata.result`. | Fixed codes keep vendor and driver text, which can hold URLs or tokens, out of the API and UI. |
| **D33** | **Launch Template Values & Project Scoping** | The D11 template is: image `WORKER_IMAGE_NAME` (default `heron-backend:latest`), user `10001:10001`, `cap_drop=["ALL"]`, `no-new-privileges`, not privileged, read-only root filesystem with a 64 MiB `tmpfs` at `/tmp` (`HOME` and `XDG_CACHE_HOME`), 512 MiB memory without swap, 1 CPU, 256 pids, no TTY, `auto_remove=False`; created on `data` and, for ingestion jobs only, connected to `egress` before start (a dbt job stays on `data`, D40); no mount except `DEV_WORKSPACE_PATH` read-only at `/app`, which must be an absolute path ending in `backend`. A validator compares the built spec with this template before every create and refuses any difference (fail closed). Labels: `heron.managed=true`, `heron.job_run_id`, `heron.job_type`, `heron.compose_project`; name `<project>-job-worker-<uuid>`. The backend reads its Compose project from its own container's `com.docker.compose.project` label, finds that project's `data` and `egress` networks by Compose labels, refuses to launch unless `data` is internal with the isolated gateway mode, and creates `egress` with the project's Compose labels when it is missing. | Scoping by project keeps `heron` and `heron-test` apart on one Docker daemon. |
| **D34** | **Log Capture & Reconciliation** | The orchestrator follows `GET /containers/{id}/logs?follow=1` and parses the multiplexed frames (no `attach`, which needs a hijacked connection through `docker-proxy`); a stream that ends while the worker still runs is followed again. Lines are numbered by `seq` across both streams, redacted (D15), stripped of NUL, capped at 8,192 characters including the truncation marker, and limited to 50,000 per job plus one truncation line; the last stdout line is kept apart as the result. Reconciliation runs when the coordinator lock is taken and when requested later: a running container is re-attached (already stored lines skipped by `seq`, timeout from `started_at`); an exited container is finalized from its logs and exit code; a container Docker confirms is gone makes the job `FAILED` (`orchestrator_restarted_or_container_lost`); labeled containers of the project without an active job are removed. A Docker error never marks a job `FAILED`. If the final status cannot be stored, the exited container is kept and reconciliation finalizes the job from it later. On backend shutdown, running workers keep running and are re-attached at the next start. | `auto_remove=False` (D4) keeps a worker's real outcome until the backend has stored it. |
| **D35** | **Docker Unavailable** | The backend starts without Docker; auth, assets and job reads keep working, and it retries every 30 seconds. Until Docker answers and the networks resolve, or while another process holds the coordinator lock, triggers get `503` (`job launcher unavailable`) and scheduled runs are skipped. `GET /api/v1/health/details` adds `docker` (`ok`, `latency_ms`) from a `/_ping` and reports `degraded` (`503`) when Docker is down; the public `GET /api/v1/health` checks only the pools, so a Docker outage never restarts the backend. `docker-proxy` has a `/_ping` healthcheck and `backend` waits for it. | Ingestion is one feature among several; it must not take the API down with it. |
| **D36** | **Vendor Key & Test-Only Vendor URL** | `COINGECKO_API_KEY` is optional (empty runs keyless with slower pacing: 10 s between requests, 2.5 s with a key) and is sent only in the `x-cg-demo-api-key` header, never in a URL; redirects are not followed. The backend holds it only to pass it to `coingecko` workers. `COINGECKO_BASE_URL` is honored only with `HERON_ALLOW_VENDOR_URL_OVERRIDE=true`, which only `docker/compose.test.yml` sets; the backend then passes both to `coingecko` workers, and the worker checks the flag again. | Keeps the key out of logs and proxies, and lets the end-to-end test use a stub vendor without a production code path. |
| **D37** | **Asset Registry API** | `data_engineer`+ can list, create and `PATCH` assets and mappings (`/api/v1/assets`, `/api/v1/assets/{id}`, `/api/v1/assets/{id}/mappings`, `/api/v1/mappings/{id}`), with a login JWT or a PAT (D24 does not cover them). There is no `DELETE`: `is_active=false` retires a row, and `PATCH` can remap or reactivate a mapping. Symbols are trimmed and upper-cased (letters, digits, `.`, `-`, at most 32); external ids allow only letters, digits and `. _ - ^ =` (at most 128), so they are safe in a URL path. Uniqueness conflicts get `409`. Trigger and job endpoints also accept PATs. | Raw rows keep asset ids, so deleting an asset would orphan history. |
| **D38** | **dbt Queue & Claim** | The dbt queue lives in `audit.job_runs`: at most one `PENDING` and one `RUNNING` dbt job, each enforced by a partial unique index. Enqueue and claim each take a transaction-scoped `pg_advisory_xact_lock` on one fixed key. Enqueue appends the requester to the `PENDING` dbt job's `args.requested_by` (`{"job_id"}` for an ingestion, `{"user_id"}` for a manual trigger; at most 100, after which only `args.requested_count` grows; `trigger_type` and `triggered_by` stay those of the first requester), or inserts a new `PENDING` dbt job. An ingestion job's `SUCCESS` and its enqueue commit in one transaction, also when reconciliation finalizes it; a `FAILED` ingestion enqueues nothing. When the launcher is ready (D35) and no dbt job is `RUNNING`, the orchestrator claims the `PENDING` job (to `RUNNING`, `started_at` set) before it creates the container, so a later success queues a new build instead of joining one that may already have read its data. It checks the queue after each enqueue, after each job ends, after each reconciliation pass and every 30 seconds. Reconciliation leaves a queued dbt job (`PENDING`, no container) alone; a `RUNNING` dbt job without a container after a restart ends `FAILED` (`orchestrator_restarted_or_container_lost`). Lost or failed builds are not retried automatically. | The rows hold the queue state, so the lock only serializes each step and cannot leak across a crash. Claiming first keeps every requester's data in a build that starts after it. |
| **D39** | **dbt Job Content & Trigger** | Every dbt job runs a full `dbt build` (no `--select`, no packages, no internet). Every ingestion `SUCCESS` queues one, and `POST /api/v1/dbt/trigger` (`data_engineer`+, login JWT or PAT) queues one manually: `202` with the queued dbt job (the existing `PENDING` one when the request joined it), `503` (`job launcher unavailable`) as in D35. Any dbt error or failing test ends the job `FAILED` (`worker_failed`). dbt jobs have a `NULL` `source_name`; `GET /api/v1/jobs` filters by `job_type` (`ingest`, `dbt`). There is no dbt cron. | One full build is simple and always consistent; coalescing (D38) keeps it from running more often than needed. |
| **D40** | **dbt Worker Contract & Template** | `python -m src.worker dbt` reads `DB_HOST`, `DB_PORT`, `DB_NAME`, `DBT_ENV_SECRET_TRANSFORMER_PASSWORD`, `HERON_JOB_RUN_ID` and the paths `DBT_PROFILES_DIR=/app`, `DBT_TARGET_PATH=/tmp/dbt/target`, `DBT_LOG_PATH=/tmp/dbt/logs`. It runs `dbt build` as a subprocess (never `--debug` or a debug log level) with an explicit environment, sends dbt output to stderr, and prints one last stdout line `{"heron_result": 1, "status", "job_run_id", "error", "build", "freshness"}` (`freshness` since IP-0005, D50); `build` holds the counts per status from `run_results.json`, `nodes`, `elapsed_seconds` and up to 50 `unique_id`s of failed nodes, never dbt messages or SQL. Exit `0` only on a successful build. The template is D33 with these differences: `data` network only, command `python -m src.worker dbt`, `heron.job_type=dbt`, and this environment. The validator checks each job against its own type's template and refuses `egress`, any other secret (ingestion password, vendor key) or any extra variable on a dbt job; an ingestion job never gets the dbt password. The backend holds `DBT_TRANSFORMER_PASSWORD` (required, placeholder refused, redacted) only to hand it to dbt workers, and never connects as `dbt_transformer`. | dbt reads only `raw` and `config` and writes only its own schemas, so it needs no internet and no other credential. |
| **D41** | **dbt Schema Mapping & Secret Naming** | Model folders map to schemas: `src/sources` → `staging`, `src/shared_dbt/intermediate` → `intermediate`, `src/domains` → `mart`; data tests build in `intermediate`. A unit test runs `dbt parse` and fails on any model or test outside its schema, or on a legacy `target_schema`/`target_database`. `profiles.yml` reads `DBT_ENV_SECRET_TRANSFORMER_PASSWORD`, which dbt scrubs from its logs; `.env` keeps `DBT_TRANSFORMER_PASSWORD`, and Compose, CI and the orchestrator map it to the dbt name. Marts grant `SELECT` to `mcp_reader` through dbt `grants` config. | A misplaced model would land where `mcp_reader` cannot read it, or where it should not; the check catches that at parse time (BL-0003). |
| **D42** | **Tracked-Asset CSV Import** | Until the Phase 5 UI import, `docker compose --profile tools run --rm import-assets` runs `python -m src.import_assets`. The tools service mounts the host folder `TRACKED_ASSETS_DIR` read-only at `/data`, joins only the `data` network and connects as `app_writer`. `tracked-assets.csv` (`id,symbol,name,category`) upserts `config.tracked_assets` by symbol; the CSV `id` goes to `metadata.csv_id`; new assets are active and an update changes only `name`, `asset_class` and `metadata.csv_id`. Both files are checked, then written in one transaction; any invalid row (with its line number and a fixed reason) writes nothing. Rows missing from the files are never touched. The import is not a job and queues no dbt build. | It writes the same registry tables the UI import will, so nothing downstream changes later. |
| **D43** | **Asset Class `commodity`** | `config.tracked_assets.asset_class` is `crypto`, `equity`, `etf` or `commodity`. The CSV import maps `stock` to `equity` and keeps `crypto` and `commodity`; any other category fails the import. | Gold and silver are tracked alongside crypto and equities. |
| **D44** | **Yahoo Parameters File** | `yahoo-finance-params.csv` (`symbol,ticker,is_active`) in the same folder is imported by the same command into `config.asset_source_mappings` (`yahoo_finance`, `external_id = ticker`, `priority` 1 on insert and kept on update). Tickers follow D37 (`GC=F` is valid). A symbol that is not a tracked asset fails the import. An asset with no row is not fetched. Interval stays daily and the window stays D29. A bad ticker is fixed by setting `is_active=false` and importing again; a run stays all-or-nothing (D31). Per-asset parameters move to the UI later. | Keeps the ticker list reviewable in one file until the UI exists. |
| **D45** | **CoinGecko Catalogues** | A `coingecko` run calls `GET /coins/list?include_platform=true` and `GET /asset_platforms` (same key, pacing, no-redirect and test URL rules as D36) and stores one row per endpoint per run in `raw.coingecko_coins` and `raw.coingecko_asset_platforms` (`batch_id`, `request_params`, the full array as `payload`, `ingested_at`, `UNIQUE (batch_id)`). Both rows insert in one transaction; an error, an empty list, a response over 64 MiB, or an item without its required text fields fails the run with no rows. It needs no mapping. Staging reads only the latest batch of each catalogue. | The catalogues are the reference data the CoinGecko price models will join on later; the per-asset `market_chart` fetch is switched off until then. |
| **D46** | **Daily Prices by Source Priority** | `int__asset_daily_prices_by_source` is the union of per-source daily price models, one row per asset, day and source, each kept only for an active asset fetched with its current active mapping; today it has one branch, Yahoo Finance (`int__asset_daily_ohlcv`). `int__unified_asset_prices` keeps one row per asset and day: the source rows are ranked by the `priority` of the asset's active mapping for that source (lowest first), then by `source_name`; the first wins, so a lower-priority source fills the days the preferred one is missing. A source without an active mapping for the asset is ignored. Each row keeps `source_name`, `external_id`, `source_priority` and `source_count`. `fct_daily_prices` holds completed UTC days only. CoinGecko daily prices are not ingested yet; a new price source adds one branch to the union. dbt unit tests prove the pick and fallback with two mocked sources. | The registry already orders sources per asset (`priority`, D3); resolving in the warehouse gives REST, MCP and the UI one answer per day. |
| **D47** | **Adjusted Close for Analytics** | The Yahoo connector fetches with `auto_adjust=False`: Yahoo's `close` is already adjusted for splits, and `adj_close` is adjusted for splits and dividends. `fct_daily_prices.adjusted_close` is `coalesce(adj_close, close)` (not null) next to the raw `open`, `high`, `low`, `close`, `adj_close` and `volume`. Every return, volatility, 52-week range, drawdown, correlation and rebased series uses `adjusted_close`; the price endpoints and tools return all of them. **Known limit:** Yahoo restates its whole history after every split or dividend, but ingestion re-fetches only a trailing window (`INGEST_LOOKBACK_DAYS`, default 30) and staging keeps the latest batch per day, so older days keep the earlier basis. After a split or dividend the series steps at the window boundary, not on the event date, and long-window figures (90-day and YTD returns, the 52-week range, compare) are off until history is reloaded with a longer window (`POST /api/v1/sources/yahoo_finance/trigger` with `{"days": 365}`); BL-0018 tracks the fix. (Corrected after the IP-0005 feature review.) | Dividend-adjusted prices give total returns; a source without `adj_close` falls back to `close`. |
| **D48** | **Agent Market Summary** | `obt_agent_market_summary` has one row per active asset: identity (`asset_id`, `symbol`, `name`, `asset_class`, `base_currency`), `last_price_date`, `last_close` (raw), `last_adjusted_close`, `last_source_name`, `return_1d`, `return_7d`, `return_30d`, `return_90d`, `return_ytd`, `volatility_30d`, `high_52w`, `low_52w`, `avg_volume_30d`. A return's base is the latest price on or before `last_price_date` minus 1, 7, 30 or 90 calendar days (YTD: the last price of the previous year); no base gives `null`. Volatility is the sample standard deviation of log returns between consecutive price rows in the 30 days up to `last_price_date`, times `sqrt(365)` for `crypto` and `sqrt(252)` otherwise, `null` with fewer than 10 returns. The 52-week range is the highest and lowest `adjusted_close` over 365 days; `avg_volume_30d` is the mean volume over 30 days. `days_since_last_price` (current UTC date minus `last_price_date`) is computed at read time, not stored, because there is no dbt cron (D39). An active asset without prices has a row of nulls. | Agents get comparable, precomputed facts in one read; a read-time age stays true between builds. |
| **D49** | **Reference Marts & Asset Snapshot** | `src/domains/reference/` maps to `mart` with the `mcp_reader` grant. `dim_dates` has one row per day from 2000-01-01 to the current UTC date at build time (`year`, `quarter`, `month`, `day_of_month`, ISO `day_of_week`, `iso_week`, `is_weekend`, `month_start`, `year_start`), built by the `date_spine` macro (`generate_series`; no dbt packages, D39). `dim_sources` comes from the seed `sources.csv` (`source_name`, `display_name`, `source_type`, `is_best_effort`). `snp_asset_metadata` is a dbt snapshot of `config.tracked_assets` (`timestamp` strategy on `updated_at`, unique key `id`) in `mart`, granted to `mcp_reader`; changes between two builds collapse into one version. Shared macros: `date_spine`, `pct_change`. A manifest test fails when a mart node lacks the `mcp_reader` grant. | Reference data and registry history for analysts without reading `config` (D8). |
| **D50** | **Source Freshness, Warn Only** | The raw sources `yahoo_finance_ohlcv`, `coingecko_coins` and `coingecko_asset_platforms` declare freshness on `ingested_at` with `warn_after` 36 hours and no error level. After a successful build (only then) the dbt worker runs `dbt source freshness --output <target>/sources.json` with the build's environment and a 120-second timeout, and adds `freshness` to its result: `{"status": "checked", "counts", "stale"}` with counts per status (`pass`, `warn`, `error`, `runtime error`, and `other` for an unknown status) and up to 50 non-passing `source.` ids, never dbt messages or timestamps. A check that fails, times out or leaves no readable report is `{"status": "unavailable"}`; after a failed build `freshness` is `null`. The orchestrator turns a malformed report into `unavailable` and stores it in `audit.job_runs.metadata.result`. Freshness never changes the job status. In a stack with the schedule off (D30) the sources warn after 36 hours; that is expected. | Staleness is visible on every build without letting best-effort Yahoo (D13) fail the warehouse. |
| **D51** | **Read-Only Domain Repositories** | Domain repositories (`src/domains/<domain>/repository.py`) take an engine only through `reader_engine`, which refuses any engine whose user is not `mcp_reader`; all SQL is parameterized and reads only `mart.*`. `MarketService` (`src/domains/market_service.py`) validates input and is shared by REST and MCP. REST gets it from `get_market_service` (the app's `mcp_reader` engine). Inside `/mcp` the request's `app` is FastMCP's own app, so the Bearer guard hands the `mcp_reader` engine to the tools in the request state, next to the verified user. A unit test fails when a domain module names another role, the databases holder or an engine factory. | The read-only boundary (D8) holds in code as well as in the database grants. |
| **D52** | **Market REST Paths, MCP Tools & Input Rules** | Analyst reads live at `GET /api/v1/market/assets` (`asset_class`, `include_inactive`), `/api/v1/market/assets/{symbol}`, `/api/v1/market/prices/{symbol}` (`start_date`, `end_date`) and `/api/v1/market/summary` (repeated `symbols`, `asset_class`), for all three roles with a login JWT or a PAT; the registry stays at `/api/v1/assets` (D37). MCP tools: `whoami`, `list_tracked_assets`, `get_price_history`, `get_market_summary`, `compare_assets`; their output schemas are the REST response models, and their descriptions state units, limits, the data lag and the source priority. Symbols are trimmed and upper-cased and follow D37; a raw list over 200 items, or a bare string, is refused. Asset detail returns any registered asset; prices, summary and compare need an active asset. An unknown or inactive symbol gets `404 not found` (REST) or the tool error `unknown symbol: <SYMBOL>`; a broken rule gets `422` (`loc`/`msg`/`type`, fixed text, never the input) or a tool error with the same text. A date range defaults to the last 90 days up to the latest price and holds at most 1,830 days; dates at the edge of the calendar are invalid input. Summary takes at most 50 symbols; compare takes 2–10 distinct symbols and returns per-symbol first and last adjusted close, total return, annualized volatility and max drawdown from each symbol's own days, Pearson correlations of log returns between consecutive dates all symbols share (`null` under 10 returns), and a series rebased to 100 on the first shared date. Prices, returns and volumes are JSON numbers. Other tool errors stay masked. | `/api/v1/assets` already served the registry; one service and one set of models keep REST and MCP answers identical. |

---

## 3. System Architecture & Runtime Topology

```text
+-----------------------------------------------------------------------------------+
|                               EXTERNAL DATA SOURCES                               |
|             CoinGecko API          |          Yahoo Finance API                   |
+-----------------------------------------------------------------------------------+
                                          |
                                          v (APScheduler / Manual / Coalesced DAG)
+-----------------------------------------------------------------------------------+
|                   EPHEMERAL JOB WORKERS (job-worker-<uuid>)                       |
|      Spawned via docker-socket-proxy | auto_remove=False | Labeled & Tracked      |
|  [Worker A: Source Ingest (ingest_writer)] -> [Worker B: dbt build (dbt_transformer)]|
+-----------------------------------------------------------------------------------+
                 | (1. Append raw + audit logs)            | (2-4. Transform & test)
                 v                                         v
+-----------------------------------------------------------------------------------+
|                            POSTGRESQL 17 DATA WAREHOUSE                           |
|  +---------+   +----------+   +--------------+   +----------+   +--------------+  |
|  | auth.*  |   | config.* |   | raw.*        |-> | staging.*|-> |intermediate.*|  |
|  | audit.* |   | (assets) |   | (Immutable)  |   | (1:1)    |   | (Resolution) |  |
|  +---------+   +----------+   +--------------+   +----------+   +--------------+  |
|                                                                        |          |
|                                                                        v          |
|                                                                 +--------------+  |
|                                                                 |   mart.*     |  |
|                                                                 | (dim/fct/obt)|  |
|                                                                 +--------------+  |
+-----------------------------------------------------------------------------------+
                                                                         |
                                     +-----------------------------------+
                                     | (mcp_reader: read-only + timeout)
                   +-----------------+-----------------+
                   v                                   v
+-----------------------------------+ +---------------------------------------------+
|     FASTAPI REST SERVER (:8000)   | |         FASTMCP SERVER (/mcp)               |
|  - Auth & Users (app_writer)      | |  - Streamable HTTP / SSE                    |
|  - Pipelines & Registry (writer)  | |  - Bearer Auth (data_analyst+)              |
|  - Domain Queries (mcp_reader)    | |  - Unified Domain Tools                     |
+-----------------------------------+ +---------------------------------------------+
                   |                                   |
                   v                                   v
+-----------------------------------+ +---------------------------------------------+
|   FRONTEND (Next.js + D3.js :3000)| |          AI AGENTS (Claude, Cursor)         |
|  Role-Aware UI & Admin Console    | |   Authenticated via Bearer Token            |
+-----------------------------------+ +---------------------------------------------+
```

### Persistent Services (`docker-compose.yml`)

1. **`db` (`postgres:17-alpine`):** Hosts warehouse, audit, config, and auth schemas with `init-roles.sql` and tuned WAL/buffer settings.
1a. **`migrate` (one-shot, `heron-backend:latest`):** Runs `alembic upgrade head` as `migrator`, then exits. `backend` starts only after it completes successfully (D19).
2. **`docker-proxy` (`tecnativa/docker-socket-proxy`):** Exposes restricted Docker Engine endpoints (`CONTAINERS`, `IMAGES`, `NETWORKS`, `POST=1`) over the internal `heron_docker` network, reachable only by `backend` (D18). This narrows the API surface but is **not** a full security boundary; worker launches are additionally constrained by the orchestrator's launch allowlist (D11).
3. **`backend` (`heron-backend:latest`, pinned `uvicorn --workers 1`):** Serves FastAPI REST (`/api/v1/*`), FastMCP (`/mcp`), `APScheduler`, and the ephemeral container/DAG orchestrator.
4. **`frontend` (Next.js standalone):** Serves the Tailwind + Shadcn + D3.js application calling the backend only server-side via `INTERNAL_API_URL`; browser requests go to same-origin Next.js routes with an `httpOnly` session cookie (D20).
5. **`job-worker-<uuid>` (Ephemeral):** Reuses `heron-backend:latest` with command overrides (`ingest` or `dbt build`), optional `DEV_WORKSPACE_PATH` bind-mount in dev, and explicit orchestrator log capture + cleanup.

**Network isolation note (D18 enforcement):** `internal: true` alone does not isolate the internal networks: the engine still forwards between bridges, so a container on `heron_egress` or `heron_edge` can reach `db` or `docker-proxy` by IP address. The internal `heron_docker` and `heron_data` networks therefore also set the bridge option `com.docker.network.bridge.gateway_mode_ipv4: isolated`, which requires Docker Engine 28 or newer. Older engines may ignore the option silently; the integration network test (`pytest -m integration`) confirms the isolation on a given host.

---

## 4. Authentication, Authorization & Identity Model

### 4.1 Identity Schema (`auth` schema)

Designed to support local email/password immediately while allowing OIDC and OAuth providers to attach cleanly later without changing `user_id` foreign keys:

* **`auth.users`**: `id (UUID PK)`, `email (UNIQUE, stored trimmed and lowercase; CHECK email = lower(btrim(email)); the ASCII, single-@ and 254-character rules are checked in the backend, D27)`, `display_name (nullable)`, `role (ENUM auth.user_role: super_admin | data_engineer | data_analyst)`, `is_active (BOOLEAN, default true)`, `sessions_valid_after (TIMESTAMPTZ, nullable; login JWTs issued earlier are rejected, D21)`, `created_at`, `updated_at`.
* **`auth.auth_accounts`**: `id (UUID PK)`, `user_id (FK -> auth.users.id)`, `provider (TEXT: 'local' | 'oidc' | 'oauth_*')`, `provider_subject (TEXT: the normalized email for 'local', the OIDC sub later)`, `password_hash (TEXT, nullable for external IdPs)`, `metadata (JSONB)`, `created_at`, `updated_at`, with unique constraint on `(provider, provider_subject)`.
* **`auth.personal_access_tokens`**: `id (UUID PK)`, `user_id (FK -> auth.users.id)`, `name`, `token_prefix (TEXT, indexed, not unique: the 8 characters after heron_pat_, for lookup and display)`, `token_hash (TEXT, UNIQUE, SHA-256 hex of the full token)`, `expires_at (nullable; NULL means the PAT never expires, D22)`, `last_used_at (nullable, written at most once per minute)`, `revoked_at (nullable)`, `created_at`. The plaintext token (`heron_pat_<43-char base64url of 32 random bytes>`, D22) is shown once at creation and never stored. Effective role is always the owning user's current role.
* Foreign keys use `ON DELETE NO ACTION`: users are deactivated, never deleted (D25). The tables get their grants only from the `migrator` default privileges: `app_writer` has `SELECT`, `INSERT`, `UPDATE`, `DELETE`; no other role, including `mcp_reader`, has access.

### 4.2 Token Transport & Verification

* Standard `Authorization: Bearer <token>` header for the **REST API** and **MCP (`/mcp`)**. The **Web UI** never exposes the token to browser JavaScript: Next.js stores the login JWT in an `httpOnly` cookie and attaches it as `Bearer` on server-side calls to the backend (D20).
* Local login via `POST /api/v1/auth/login` (`email` + `password`) issues a signed HS256 Bearer JWT containing `sub` (`user_id`), `role`, `iat`, `exp`, with a fixed TTL from `JWT_TTL_MINUTES` (default 60 minutes, no refresh). The response is `{access_token, token_type: "bearer", expires_in}` with `expires_in` in seconds and `Cache-Control: no-store`. Every failure is the same `401 invalid credentials`; the login limiter answers `429` (D26). `GET /api/v1/auth/me` returns the caller's `id`, `email`, `display_name`, `role` and `is_active`.
* Login sessions end on expiry, or earlier through `auth.users.sessions_valid_after` (D21): a self password change (`POST /api/v1/auth/password`, which returns a fresh JWT), an admin password reset, and a deactivation all set it. Logout only clears the browser cookie.
* Personal Access Tokens (D12, D22) are accepted as the same `Bearer` credential on REST and `/mcp`; the verifier distinguishes them by the `heron_pat_` prefix, looks up candidates by `token_prefix`, compares SHA-256 hashes in constant time, and rejects revoked or expired tokens and inactive users. Users manage their own PATs (`GET/POST/DELETE /api/v1/auth/tokens`, `expires_in_days` 1–365, default 90, or `null` for no expiry); `super_admin` lists and revokes any user's PATs (`GET /api/v1/admin/users/{id}/tokens`, `DELETE /api/v1/admin/users/{id}/tokens/{token_id}`). Revocation sets `revoked_at`. Creating or revoking a PAT, changing the password, and the `super_admin` writes (create a user, `PATCH` a user, revoke a user's PAT) need a login JWT; a PAT gets `403` (D24). Admin reads accept a PAT.
* Every response carries an `X-Request-ID` correlation ID (a well-formed caller value is kept, else a new one). Responses to requests with `Authorization`, and every `/mcp` response, are `Cache-Control: no-store`. An unhandled REST error returns `500 {"detail": "internal error", "correlation_id": ...}` and an unexpected MCP tool error returns `internal error (correlation id ...)`; the traceback is logged once, redacted, with the same ID (Phase 5a).
* One shared verifier serves REST and `/mcp`. Every authenticated request checks the signature and expiry (JWT) or the hash, `revoked_at` and `expires_at` (PAT), then loads the user from `auth.users` through `app_writer` and uses the current `is_active` and `role`; the JWT `role` claim is informational only (D28). Every rejection is `401 invalid credentials` with `WWW-Authenticate: Bearer`, and logs carry only a fixed reason code.
* `/mcp` serves FastMCP over streamable HTTP. The verifier runs before FastMCP on every request. Each MCP session is bound to the `auth.users` id that opened it, and session ids are redacted from logs (D28). `whoami` (caller's id, email and role) reads no domain data; since Phase 4 the market tools read `mart.*` as `mcp_reader` (D51, D52).
* Next.js (D20): `POST /api/session/login` and `POST /api/session/logout` are route handlers; the login handler sets the `heron_session` cookie (`HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, `Max-Age` = `expires_in`) and redirects. The same-origin proxy `/api/v1/*` forwards only `Accept`, `Content-Type` and `Authorization: Bearer <session JWT>`; it refuses `/api/v1/auth/login` (`404`) and never forwards `/mcp`. A proxied password change moves the fresh JWT into the cookie and returns a fixed body. A backend `401` clears the cookie. Every mutating request to a route handler needs an `Origin` whose host equals the request host, else `403`. Page gating uses the role from `GET /api/v1/auth/me`, never from the JWT.

### 4.3 Application RBAC & DB Pool Mapping

| Capability | `super_admin` | `data_engineer` | `data_analyst` | Backing DB Pool |
| :--- | :---: | :---: | :---: | :--- |
| Query unified domain APIs (`/api/v1/market/assets`, `/api/v1/market/prices/{symbol}`, `/api/v1/market/summary`; D52) | Yes | Yes | Yes | `mcp_reader` |
| Connect & call FastMCP tools (`/mcp`) | Yes | Yes | Yes | `mcp_reader` (domain tools); `app_writer` for Bearer verification only (D28) |
| View Analytics & D3.js charts in UI | Yes | Yes | Yes | `mcp_reader` |
| Manage tracked assets & vendor mappings (`config.*`) | Yes | Yes | No (`403`) | `app_writer` |
| Trigger/schedule ingestion & dbt jobs; view `audit.job_runs` & logs | Yes | Yes | No (`403`) | `app_writer` |
| List users (`GET /api/v1/admin/users`) | Yes | No (`403`) | No (`403`) | `app_writer` |
| Create & change users and roles (`POST /api/v1/admin/users`, `PATCH /api/v1/admin/users/{id}`; login JWT only, D24) | Yes | No (`403`) | No (`403`) | `app_writer` |
| List any user's PATs (`GET /api/v1/admin/users/{id}/tokens`) | Yes | No (`403`) | No (`403`) | `app_writer` |
| Revoke any user's PAT (`DELETE /api/v1/admin/users/{id}/tokens/{token_id}`; login JWT only, D24) | Yes | No (`403`) | No (`403`) | `app_writer` |
| Read own profile (`GET /api/v1/auth/me`) | Yes | Yes | Yes | `app_writer` |
| Edit own display name (`PATCH /api/v1/auth/me`, login JWT only; empty clears it) | Yes | Yes | Yes | `app_writer` |
| List own Personal Access Tokens (`GET /api/v1/auth/tokens`) | Yes | Yes | Yes | `app_writer` |
| Create & revoke own PATs, change own password (login JWT only, D24) | Yes | Yes | Yes | `app_writer` |
| Detailed health (`/api/v1/health/details`) | Yes | Yes | No (`403`) | both pools |
| Liveness (`/api/v1/health`) | Public (no token) | Public | Public | both pools |
| Login (`POST /api/v1/auth/login`) | Public (no token) | Public | Public | `app_writer` |

A missing or invalid credential gets `401`; a valid credential without the role gets `403`. On a "login JWT only" capability, a PAT also gets `403`. The Bearer verifier and the auth and admin endpoints read and write `auth.*` through `app_writer`, because `mcp_reader` has no access to `auth` (D8, D28).

### 4.4 Idempotent User Seeding

A startup/CLI seed routine creates **1 account per role** idempotently (updating nothing if email already exists):
* **`super_admin`** (mandatory — configured via `SEED_SUPERADMIN_EMAIL` / `SEED_SUPERADMIN_PASSWORD`; startup fails fast if missing, empty, or `change-me`).
* **`data_engineer`** (optional dev/QA account via `SEED_DATA_ENGINEER_EMAIL` / `SEED_DATA_ENGINEER_PASSWORD`).
* **`data_analyst`** (optional dev/QA account via `SEED_DATA_ANALYST_EMAIL` / `SEED_DATA_ANALYST_PASSWORD`).

Rules: an optional pair is skipped when both values are empty and refused when only one is set. Seed emails are normalized (D27) and must be distinct; seed passwords follow the password policy (D23). The backend seeds at startup as `app_writer` and exits if the seed fails; `docker compose exec backend python -m src.cli seed` runs the same code. Both run in one transaction under a Postgres advisory lock, so concurrent runs never create a duplicate. An existing email is never changed: no password, role, or status update. Output and logs carry only counts, roles and emails.

---

## 5. Database & Warehouse Architecture (PostgreSQL 17 + dbt)

### 5.1 Schemas & Postgres Roles

* **Schemas:** `auth`, `config`, `audit`, `raw`, `staging`, `intermediate`, `mart`.
* **Postgres Roles:**
  * `migrator`: Owns `auth`, `config`, `audit`, `raw` and their objects. Used only by the one-shot `migrate` service; never by `backend` at runtime (D19).
  * `app_writer`: Read/write on `auth`, `config`, `audit`. No privilege on `raw`, `staging`, `intermediate`, or `mart`.
  * `ingest_writer`: `INSERT`/`SELECT` on `raw`, `SELECT` on `config`. Used only by ingestion workers (D17).
  * `dbt_transformer`: `SELECT` on `raw` and `config`; owns and fully writes `staging`, `intermediate`, `mart`.
  * `mcp_reader`: Strictly `SELECT` on `mart` only, hardened with `default_transaction_read_only = on` and a conservative `statement_timeout`.
* **Privilege Invariant:** `init-roles.sql` declares `ALTER DEFAULT PRIVILEGES FOR ROLE migrator ...` and `ALTER DEFAULT PRIVILEGES FOR ROLE dbt_transformer ...` (tables and sequences) so objects created later by Alembic or dbt inherit the correct cross-role grants automatically.
* **Grant Lifecycle (D19):** `init-roles.sql` runs only when the data volume is first created. After that, change grants on `migrator`-owned objects in Alembic migrations, grants on dbt models through dbt `grants` config (e.g. `+grants: {select: ['mcp_reader']}` on `mart`), and roles or role attributes through the idempotent role bootstrap script. Never rely on editing `init-roles.sql` alone.
* **Credentials (D15):** Role passwords are never hard-coded in `init-roles.sql`. The init step reads them from environment variables (e.g. a `docker-entrypoint-initdb.d` shell script wrapping the SQL with `psql -v`), sourced from the git-ignored `.env`.

### 5.2 4-Tier dbt Layering

| Layer / Schema | Materialization | Naming Convention | Rules & Responsibilities |
| :--- | :--- | :--- | :--- |
| **`raw`** | Append-only tables (Alembic) | `raw.<source>_<entity>` | Immutable landing zone (`JSONB` payload, `ingested_at TIMESTAMPTZ`, `batch_id UUID`, source metadata). |
| **`staging`** | `view` (or `incremental`) | `stg_<source>__<entity>` | 1:1 per raw table. Unpacks JSONB, renames to `snake_case`, casts to `NUMERIC(24,8)` & UTC `TIMESTAMPTZ`, deduplicates via `ROW_NUMBER()`. Zero cross-source joins. |
| **`intermediate`** | `table` or `ephemeral` | `int__<domain>_<concept>` | Cross-source joins, entity resolution via `config.asset_source_mappings`, source priority/fallback, time-spine alignment. |
| **`mart`** | `table` or `incremental` | `dim_`, `fct_`, `snp_`, `obt_` | Indexed business-ready models tuned for sub-50ms reads. Phase 3: `dim_assets`, `dim_coingecko_coins`, `dim_coingecko_asset_platforms`, `fct_daily_ohlcv`; Phase 4: `dim_dates`, `dim_sources`, `fct_daily_prices`, `obt_agent_market_summary`, the snapshot `snp_asset_metadata` (D46–D49). |

* **Raw Corrections:** Pipeline code never updates or deletes `raw` rows. To correct bad data, append a new batch and let staging deduplication select the latest record. Changing existing `raw` rows requires an Alembic migration and explicit human approval.
* **dbt Configuration Invariants:**
  * Custom `generate_schema_name` macro so `+schema: staging|intermediate|mart` targets exact schemas rather than `public_staging`.
  * Explicit `model-paths`, `macro-paths`, `snapshot-paths`, `seed-paths`, and `test-paths` in `backend/dbt_project.yml`.

### 5.3 DB-Backed Asset & Entity Resolution Registry (`config` schema)

* **`config.tracked_assets`**: `id (UUID PK)`, `symbol` (e.g. `BTC`, `AAPL`), `name`, `asset_class` (`crypto` | `equity` | `etf` | `commodity`, D43), `base_currency` (`USD`), `is_active`, `metadata (JSONB)`, `created_at`, `updated_at`.
* **`config.asset_source_mappings`**: `id (UUID PK)`, `asset_id (FK -> config.tracked_assets.id)`, `source_name` (`coingecko` | `yahoo_finance`), `external_id` (`bitcoin`, `BTC-USD`), `priority (INT)`, `is_active`, `created_at`, `updated_at`.
* **Idempotent Starter Seed:** `BTC` (`coingecko:bitcoin`, `yahoo_finance:BTC-USD`), `ETH` (`coingecko:ethereum`, `yahoo_finance:ETH-USD`), `AAPL` (`yahoo_finance:AAPL`), and `SPY` (`yahoo_finance:SPY`). The seed runs inside the config migration as `migrator` with `ON CONFLICT DO NOTHING`.
* **Constraints:** `symbol` is unique; a mapping is unique per `(source_name, external_id)` and per `(asset_id, source_name)`; `priority` is 1–1000. A worker reads only rows where both the asset and the mapping are active.
* **API:** list, create and `PATCH` for `data_engineer`+; no delete (D37).
* **CSV Import:** `tracked-assets.csv` and `yahoo-finance-params.csv` load into these tables with the `import-assets` tools command (D42, D44).

---

## 6. Ephemeral Worker Engine & DAG Orchestration

1. **Container Spawning (`orchestrator.py`):**
   * Connects to `docker-proxy` via `DOCKER_HOST`.
   * Builds every container from a single fixed launch template (D11): image pinned to `WORKER_IMAGE_NAME`, `privileged=False`, `cap_drop=["ALL"]`, `security_opt=["no-new-privileges"]`, non-root user, networks per D18 (ingestion: `heron_data` + `heron_egress`; dbt: `heron_data` only), memory/CPU/pids limits, and no host mounts besides the dev-only `DEV_WORKSPACE_PATH`. Callers supply only a job type and validated arguments.
   * Spawns containers with `auto_remove=False` and labels `heron.managed=true`, `heron.job_run_id=<uuid>`, `heron.job_type=ingest|dbt`, `heron.compose_project=<project>`; it touches only containers and networks of its own Compose project (D33).
   * In dev, attaches bind-mounts when `DEV_WORKSPACE_PATH` is set; in prod/CI, runs strictly from the baked image.
2. **Log Streaming & Cleanup:**
   * Async orchestrator task follows the container logs (`/containers/{id}/logs?follow=1`, D34) and streams `stdout`/`stderr` into `audit.job_logs` (`id BIGSERIAL`, `job_run_id FK`, `seq`, `stream stdout|stderr`, `ts`, `line`; index on `(job_run_id, seq)`), records exit code in `audit.job_runs`, parses dbt `target/run_results.json` summary into `audit.job_runs.metadata` for dbt jobs, and removes the container in a `finally:` block once the final status is stored (if that write fails, the exited container is kept for reconciliation, D34).
   * Before writing a log line, the orchestrator redacts every known secret value (role passwords, JWT secret, vendor API keys) and masks `Authorization`/token patterns (D15). Workers receive only the credentials their job type needs (`ingest_writer` + vendor key for ingestion, `dbt_transformer` for dbt), never the backend's full environment.
   * Log retention is configurable (`JOB_LOG_RETENTION_DAYS`); a scheduled cleanup prunes old `audit.job_logs` rows while keeping `audit.job_runs` history.
3. **Orphan Recovery:**
   * On `backend` startup, query `audit.job_runs` where `status IN ('PENDING', 'RUNNING')` and reconcile against live Docker containers labeled `heron.managed=true`: re-attach monitoring if alive, finalize from logs and exit code if exited, or mark `FAILED` (`reason: orchestrator_restarted_or_container_lost`) if Docker confirms it is missing. A Docker error never fails a job (D34).
4. **Coalescing DAG Queue & Locking:**
   * `APScheduler` and the orchestrator run inside `backend` pinned to `uvicorn --workers 1` and guarded by a Postgres coordinator advisory lock.
   * Source failures are isolated: a failed `yahoo_finance` run (best-effort, D13) never blocks `coingecko` ingestion or a dbt build triggered by another source.
   * When an ingestion job reaches `SUCCESS`, it enqueues a downstream `dbt build` request into a coalescing queue (1 active dbt run + at most 1 pending coalesced run) stored in `audit.job_runs` and serialized by a transaction-scoped `pg_advisory_xact_lock`, so concurrent source completions never collide or silently drop a warehouse refresh (D38).

---

## 7. Repository Layout & Application Stack

### 7.1 Target Monorepo Layout (`heron-dwh/` root)

```text
heron-dwh/
├── .github/workflows/
├── docs/
│   ├── financial-mcp-data-warehouse-specification-plan.md  # Initial draft (reference)
│   └── heron-dwh-specification-and-plan.md                 # Living canonical spec & tracker
├── docker/
│   ├── postgres/
│   │   ├── init-roles.sql           # First-boot schemas, roles, default privileges
│   │   └── bootstrap-roles.sh       # Idempotent, re-runnable role bootstrap (D19)
│   ├── backend.Dockerfile
│   └── frontend.Dockerfile
├── docker-compose.yml
├── .env.example                     # Committed placeholders; real .env is git-ignored (D15)
├── backend/
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── dbt_project.yml
│   ├── profiles.yml
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── tests/
│   └── src/
│       ├── main.py                  # FastAPI + FastMCP mount + lifespan coordinator
│       ├── mcp_app.py               # FastMCP tools (mcp_reader + Bearer auth)
│       ├── core/                    # Config, DB engines, auth/RBAC, worker, orchestrator
│       ├── auth/                    # Auth & admin user routers/services
│       ├── sources/                 # Vendor-isolated ingestion + staging dbt
│       │   ├── coingecko/
│       │   └── yahoo_finance/
│       ├── domains/                 # Unified domain routers/repos + mart dbt
│       │   ├── assets/
│       │   ├── market_prices/
│       │   ├── reference/           # dim_dates, dim_sources (D49)
│       │   ├── market_service.py    # shared by REST and MCP (D51)
│       │   └── models.py
│       └── shared_dbt/              # macros/, intermediate/, snapshots/, seeds/, tests/
└── frontend/
    ├── package.json
    ├── pnpm-lock.yaml
    └── src/
        ├── shared/                  # api/ (openapi-fetch + schema.d.ts), auth/, components/, lib/
        ├── features/                # assets/, market-prices/, sources/, admin-users/
        └── app/                     # login/, assets/, market/, engineering/sources/, admin/users/
```

### 7.2 Backend & Frontend Contracts

* **Backend (`Python 3.14` / `uv`):** `FastAPI`, `FastMCP`, `SQLAlchemy 2.0 (async)`, `asyncpg`, `Alembic`, `pydantic-settings`, `httpx`, `docker`, `APScheduler`, `dbt-postgres`, `pyjwt` / `pwdlib` (argon2), `yfinance` (best-effort Yahoo connector, D13).
* **Frontend (`TypeScript` / `pnpm` / `Next.js`):** `Tailwind CSS`, `Shadcn/UI`, `D3.js`, `@tanstack/react-query`, `openapi-fetch`, `openapi-typescript`. CI validates `schema.d.ts` matches FastAPI's `/openapi.json`.

---

## 8. Phased Implementation Plan & Living Progress Tracker

> **How to use this tracker:** Before starting a phase, review its deliverables and constraints. When a phase finishes, update its status, completion date, and verification notes directly in the table and phase log below.

### Phase Status Summary

| Phase | Name | Status | Target Focus | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | Monorepo Scaffolding & Infrastructure Baseline | `Completed` | Docker Compose, Postgres RBAC, `uv`, `dbt`, Next.js shell | Accepted 2026-12-13 (PR #2) |
| **Phase 1** | Core Auth, Extensible Identity & Application RBAC | `Completed` | Bearer auth, `users`/`auth_accounts`, 3 roles, seed users, `/mcp` auth | Accepted 2026-12-14 (IP-0002, PR #11) |
| **Phase 2** | DB Asset Registry, Raw Zone & Ephemeral Worker Engine | `Completed` | `audit.job_runs`, `config` registry, `raw.*`, connectors, `docker-proxy` runner | Accepted 2026-12-15 (IP-0003, PR #18) |
| **Phase 3** | 4-Tier dbt Warehouse Layering & DAG Chaining | `Completed` | `staging`/`intermediate`/`mart` models, `dbt test`, coalescing DAG trigger | Accepted 2026-12-16 (IP-0004) |
| **Phase 4** | Unified Domain REST API & FastMCP Agent Server | `Completed` | `mcp_reader` repos, domain REST endpoints, FastMCP tools | Accepted 2026-12-17 (IP-0005) |
| **Phase 5** | Frontend UI, D3.js Charts, Admin Consoles & CI/CD | `In Progress` | Delivered as sub-phases 5a–5e; complete only after 5e | — |
| **Phase 5a** | Foundation & Access | `Completed` | App shell, typed API client, sign-in, account settings, frontend CI | Accepted 2026-12-19 (IP-0006, PR #39) |
| **Phase 5b** | Markets | `Not Started` | Markets overview, D3 candlestick/volume, compare | — |
| **Phase 5c** | Data Pipeline | `Not Started` | Overview, lineage, model and source pages, Jobs and log viewer | — |
| **Phase 5d** | Administration | `Not Started` | Users console, per-user tokens, admin placeholders | — |
| **Phase 5e** | End-to-End & Acceptance | `Not Started` | Playwright cross-role workflow, Phase 5 Exit Criteria | — |
| **Phase 6** | Trades, Portfolio PnL & OIDC/OAuth SSO *(Future)* | `Deferred` | Trades source, `fct_trades`, `aggr_financial_daily_pnl`, OIDC/OAuth | — |

---

### Phase 0: Monorepo Scaffolding & Infrastructure Baseline

* **Goal:** Establish the `heron-dwh/` monorepo layout, 4-service Docker Compose baseline, Postgres 17 schemas and RBAC roles, `uv` backend with dual DB engines, `dbt` configuration, and `pnpm` Next.js shell.
* **Deliverables:**
  1. `docker-compose.yml` with `db` (`postgres:17-alpine`), one-shot `migrate`, `docker-proxy` (`tecnativa/docker-socket-proxy`), `backend` (`uvicorn --workers 1`), and `frontend`, on the four networks from D18.
  2. `docker/postgres/init-roles.sql` (plus env-driven wrapper) creating schemas (`auth`, `config`, `audit`, `raw`, `staging`, `intermediate`, `mart`) and roles (`migrator`, `app_writer`, `ingest_writer`, `dbt_transformer`, `mcp_reader` with `FOR ROLE` default privileges, `default_transaction_read_only = on`, and `statement_timeout`), with role passwords sourced from `.env` (D15), plus the idempotent `bootstrap-roles.sh` (D19).
  3. Backend `uv` workspace with `pydantic-settings`, dual async SQLAlchemy engines (`app_writer` & `mcp_reader`), Alembic config, public liveness `GET /api/v1/health`, and `GET /api/v1/health/details` (per-pool checks; unauthenticated until Phase 1 adds the `data_engineer`+ guard, D16).
  4. `backend/dbt_project.yml` + `profiles.yml` + custom `generate_schema_name` macro.
  5. Frontend `pnpm` Next.js + Tailwind + Shadcn + D3.js boilerplate configured with server-side `INTERNAL_API_URL` only (D20).
  6. Committed `.env.example` covering every required variable; `.env` git-ignored; no secrets in tracked files; backend fails fast on missing or placeholder secrets (D15).
  7. Gitleaks secret-scan GitHub Action on pull requests and pushes to `main`.
* **Exit Criteria:**
  * `docker compose up` runs `migrate` to completion, then starts `db`, `docker-proxy`, `backend`, and `frontend` cleanly.
  * `dbt debug` passes using `dbt_transformer`.
  * Automated DB check, run against a database built from `init-roles.sql` + migrations, proves: `mcp_reader` cannot write or read `raw`/`auth`; `ingest_writer` cannot read `auth`/`audit` or write `config`; `app_writer` cannot touch `raw`; `backend` holds no `migrator` credentials.
  * Network check proves a dbt worker cannot reach the internet and no worker can reach `docker-proxy`.
  * `GET /api/v1/health` returns `503` when a DB pool is unavailable.
  * `GET /api/v1/health` returns `200 OK` and backs the Compose healthcheck; frontend renders the base shell.
  * `git grep` finds no hard-coded passwords or secrets in tracked files.
* **Completion note (2026-12-13):** Accepted by the human and merged in PR #2 (IP-0001). Every Exit Criterion was verified live after the final change: the stack starts with `migrate` exiting 0; `dbt debug` passes as `dbt_transformer`; the integration suite (247 tests) proves the role and network boundaries; health returns `200`, and `503` with `db` stopped; the frontend renders the shell; gitleaks finds no secrets. CI and the secret scan pass on the PR. D18 needs `gateway_mode_ipv4: isolated` on the internal networks (Docker Engine 28+), verified on OrbStack only. Follow-ups: BL-0001 to BL-0006.

---

### Phase 1: Core Auth, Extensible Identity & Application RBAC

* **Goal:** Implement Bearer token authentication, extensible `users` + `auth_accounts` identity tables, 3-role RBAC enforcement across REST, `/mcp`, and Frontend, and idempotent 3-role seeding.
* **Deliverables:**
  1. Alembic migration `0002_auth_schema` for `auth.users` (with `sessions_valid_after`, D21), `auth.auth_accounts` (`provider='local'`, OIDC/OAuth-ready structure) and `auth.personal_access_tokens` (spec 4.1).
  2. Password hashing (`argon2`, 12–128 characters, D23) and HS256 Bearer JWT issuance/verification (`POST /api/v1/auth/login`, `GET /api/v1/auth/me`), with `JWT_SECRET_KEY` and `JWT_TTL_MINUTES` (D21), and the in-process login limiter (D26).
  3. FastAPI dependency guards (`require_roles("super_admin")`, `require_roles("super_admin", "data_engineer")`, and the login-session-only guard, D24) and the Bearer guard in front of FastMCP at `/mcp`, with a `whoami` tool and MCP sessions bound to the user (D28).
  4. `super_admin` user management endpoints (`GET/POST/PATCH /api/v1/admin/users`) with immutable emails (D27), the last active `super_admin` guard (D25), and login JWT only for the writes (D24).
  4a. Personal Access Tokens (D12, D22): `GET/POST/DELETE /api/v1/auth/tokens`, `GET /api/v1/admin/users/{id}/tokens`, `DELETE /api/v1/admin/users/{id}/tokens/{token_id}`, and the shared Bearer verifier accepting JWTs and PATs on REST and `/mcp`.
  4b. Guard `GET /api/v1/health/details` with `data_engineer`+ (D16).
  4c. Password change `POST /api/v1/auth/password` and admin password reset through `PATCH /api/v1/admin/users/{id}` (D23).
  5. Idempotent CLI/startup seed creating 1 `super_admin` (mandatory), 1 `data_engineer`, and 1 `data_analyst` (both optional), serialized by an advisory lock (spec 4.4).
  6. Frontend login via Next.js server-side handler, `httpOnly` session cookie, same-origin route-handler proxy with `Origin` check, and role-aware route/menu gating from `GET /api/v1/auth/me` (D20, spec 4.2).
* **Exit Criteria:**
  * All 3 seeded accounts can log in and receive valid Bearer tokens.
  * `data_analyst` gets `403` on engineering/admin endpoints; `data_engineer` gets `403` on user admin endpoints.
  * `/mcp` rejects missing/invalid tokens with `401` and accepts valid Bearer JWTs and PATs.
  * A revoked or expired PAT is rejected with `401`; a PAT of a deactivated user is rejected.
  * Integration tests cover auth, role enforcement, and idempotent seeding.
  * No token is readable from browser JavaScript (`document.cookie`, `localStorage`); a cross-origin mutating request to the Next.js proxy is rejected.
* **Completion note (2026-12-14):** Accepted by the human (IP-0002, PR #11). Every Exit Criterion was verified after the final change: the integration suite (487 tests, including `test_phase1_exit_criteria.py`) passes against the full stack started in a disposable Compose project; unit tests (198), ruff, `dbt parse`, eslint, `tsc --noEmit` and `pnpm build` pass; gitleaks finds no secrets in the history. Decisions D21–D28 were added during the phase, including login-session-only credential management and admin writes (D24) and MCP sessions bound to the user (D28). Follow-ups: BL-0005, BL-0009, BL-0010, BL-0011.

---

### Phase 2: DB Asset Registry, Raw Landing Zone & Ephemeral Worker Engine

* **Goal:** Build the DB-backed tracked asset registry, `audit` & `raw` migrations, `BaseSource` connectors (`coingecko`, `yahoo_finance`), and the `docker-proxy`-backed ephemeral container orchestrator.
* **Deliverables:**
  1. Alembic migrations for `audit.job_runs` (status, exit code, container metadata, JSONB metadata), `audit.job_logs` (D14), `config.tracked_assets`, `config.asset_source_mappings`, and `raw.*` tables (`raw.coingecko_market_chart`, `raw.yahoo_finance_ohlcv`).
  2. Idempotent starter asset seed (`BTC`, `ETH`, `AAPL`, `SPY` with vendor mappings).
  3. Asset & Mapping CRUD endpoints (`data_engineer`+ via `app_writer`).
  4. `BaseSource` contract (`fetch()`, `validate()`, `load_raw()`), `SourceRegistry`, and `coingecko` + `yahoo_finance` (`yfinance`, best-effort with rate limiting and retry/backoff, D13) connectors reading active mappings from `config.*` and writing `raw.*` as `ingest_writer` (D17).
  5. `orchestrator.py` + `worker.py` entrypoint:
     * Spawns labeled containers via `docker-proxy` (`auto_remove=False`) from the fixed launch template (D11).
     * Streams stdout/stderr into `audit.job_logs` and removes containers in `finally:` once the final status is stored (D34).
     * Startup orphan reconciliation + coordinator advisory lock + `APScheduler` + `DEV_WORKSPACE_PATH` dev bind-mount support.
  6. Trigger & job telemetry endpoints (`POST /api/v1/sources/{source}/trigger`, `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/logs?after_seq=`) restricted to `data_engineer`+, and a `docker` entry in `GET /api/v1/health/details` (D35). Details in D29–D37.
* **Exit Criteria:**
  * `data_engineer` triggers CoinGecko or Yahoo ingestion $\rightarrow$ ephemeral container starts via `docker-proxy`, pulls active DB-mapped assets, appends into `raw.*`, persists logs in `audit.job_logs` (lifecycle in `audit.job_runs`), and self-cleans.
  * Simulated backend restart reconciles orphaned `RUNNING` jobs cleanly.
  * Unit tests prove the launch template rejects non-allowlisted images, privileged mode, extra mounts, and raw Docker kwargs; an inspected live worker shows dropped capabilities, non-root user, and resource limits.
* **Completion note (2026-12-15):** Accepted by the human (IP-0003, PR #18). Every Exit Criterion was verified after the final change: the integration suite (683 tests, including `test_phase2_exit_criteria.py`) runs real workers through `docker-proxy` against a stub vendor in a disposable Compose project. It covers trigger to `raw.*` rows and container removal, a failing vendor, the three restart cases, a hardened live worker, and no secret in logs, results or responses. Unit tests (448, including the launch validator), ruff, `dbt parse`, eslint and `tsc --noEmit` pass; gitleaks finds no secrets in the history. The run against the real vendors is a manual check and was not run by the agent. Decisions D29–D37 were added during the phase. Follow-ups: BL-0012.

---

### Phase 3: 4-Tier dbt Warehouse Layering & Automated DAG Chaining

* **Goal:** Implement source-isolated staging models, an intermediate daily price model, indexed reference and price marts, dbt tests, and automated coalescing DAG chaining from ingestion to `dbt build`. Rescoped during IP-0004 to simple sources (D42–D45); cross-source price resolution and the remaining marts move to Phase 4.
* **Deliverables:**
  1. CoinGecko catalogue ingestion (`raw.coingecko_coins`, `raw.coingecko_asset_platforms`, D45), the tracked-asset and Yahoo parameter CSV import (D42–D44), and the `commodity` asset class.
  2. Staging models `stg_coingecko__coins`, `stg_coingecko__asset_platforms` (latest batch) and `stg_yahoo_finance__ohlcv` (JSONB unpack, `NUMERIC(24,8)`, latest batch per day, zero joins).
  3. `int__asset_daily_ohlcv` (Yahoo prices for active assets and their current active mapping) and marts `dim_assets`, `dim_coingecko_coins`, `dim_coingecko_asset_platforms`, `fct_daily_ohlcv` with indexes, `mcp_reader` grants and tests (`not_null`, `unique`, `relationships`, `accepted_values`), plus the schema mapping check (D41).
  4. The dbt worker and template (D40), the coalescing queue (D38), and `POST /api/v1/dbt/trigger` (D39), with the `run_results.json` summary in `audit.job_runs.metadata`.
* **Exit Criteria:**
  * Completing an ingestion run automatically triggers an ephemeral `dbt build` container that populates `mart.*` and passes `dbt test`.
  * Concurrent ingestion completions coalesce without dropping a dbt refresh.
  * A forced `yahoo_finance` failure does not prevent `coingecko` ingestion or its downstream dbt build.
  * `mcp_reader` can query `mart.*` and remains blocked from `raw`/`staging`/`intermediate`.
* **Completion note (2026-12-16):** Accepted by the human (IP-0004). Every Exit Criterion was verified after the final change: the integration suite (792 tests, including `test_phase3_exit_criteria.py`) runs real ingestion and dbt workers through `docker-proxy` against a stub vendor in a disposable Compose project. It covers an ingestion run that queues a `dbt build` which populates `mart.*` and passes its tests, coalescing of concurrent completions, a forced `yahoo_finance` failure that leaves `coingecko` and its dbt build unaffected, and `mcp_reader` reading `mart.*` but blocked from `raw`, `staging` and `intermediate`. Unit tests (556), ruff, `dbt parse`, eslint and `tsc --noEmit` pass; gitleaks finds no secrets in the history. The live check against the real vendors is manual and was not run by the agent. The phase was rescoped to simple sources; decisions D38–D45 were added, and cross-source price resolution and the remaining marts move to Phase 4. Follow-ups: BL-0013, BL-0014.

---

### Phase 4: Unified Domain REST API & FastMCP Agent Server

* **Goal:** Expose unified domain data through `mcp_reader`-backed FastAPI endpoints and FastMCP tools with strict Bearer auth (`data_analyst`+).
* **Deliverables:**
  0. Models deferred from Phase 3: shared macros, the `dim_dates` spine, `dim_sources`, the `snp_asset_metadata` snapshot, `int__asset_daily_prices_by_source` and `int__unified_asset_prices` with `config.asset_source_mappings` priority resolution, `fct_daily_prices` with `adjusted_close`, `obt_agent_market_summary`, and warn-only source freshness reported by the dbt worker (D46–D50). CoinGecko daily prices were moved out of Phase 4 during IP-0005: prices come from Yahoo Finance only, and a new source adds one branch to the union (D46).
  1. Async read repositories bound strictly to the `mcp_reader` engine (D51).
  2. Domain REST routers under `/api/v1/market/*`: `assets`, `assets/{symbol}`, `prices/{symbol}`, `summary` (available to `data_analyst`, `data_engineer`, `super_admin`). The paths moved from the draft's `/api/v1/assets`, `/api/v1/market-prices` and `/api/v1/market-summary` because `/api/v1/assets` is the registry (D37, D52).
  3. FastMCP server (`src/mcp_app.py`, served at `/mcp` by a route behind the Bearer verifier) with rich tool descriptions and Pydantic output schemas: `list_tracked_assets`, `get_price_history`, `get_market_summary`, `compare_assets` (D52).
  4. Automated tests verifying RBAC access, MCP tool execution, and read-only DB enforcement.
* **Exit Criteria:**
  * MCP Inspector / Claude Desktop authenticates to `/mcp` with a `data_analyst` Bearer token, discovers all tools, and retrieves market analytics resolved by source priority across the registered sources (Yahoo prices with the registry and CoinGecko catalogue data), with zero write permissions. Two-source priority resolution is proven by dbt unit tests until a second price source exists. (Amended during IP-0005; the draft said "cross-source market analytics".)
* **Completion note (2026-12-17):** Accepted by the human (IP-0005). Every automated Exit Criterion was verified after the final change: the integration suite (818 tests, including `test_phase4_exit_criteria.py`) runs the real backend container and a real dbt worker in a disposable Compose project; a FastMCP client over HTTP with a `data_analyst` PAT lists the five tools and gets market analytics from each, gets `401` without a credential, and has no write access. Unit tests (634), ruff, `dbt parse` and gitleaks pass. The agent also ran a live Yahoo ingestion, dbt build, market REST and MCP over HTTP on the development stack. The manual MCP Inspector / Claude Desktop check is deferred by the human until the UI is live (Phase 5). Decisions D46–D52 were added and D40 amended; the review corrected D47 and recorded the Yahoo adjustment-basis limit. Follow-ups: BL-0015, BL-0016, BL-0017, BL-0018.

---

### Phase 5: Frontend UI, D3.js Visualizations, Admin Consoles & CI/CD

* **Goal:** Deliver the typed Next.js + D3.js analytics workbench, Data Engineering & Super Admin consoles, and automated CI checks.
* **Wireframes:** "Heron workbench wireframes" design canvas, https://claude.ai/artifact/NbcQCowUq25vvXPjtUewz7 (private; ask the owner for access). It is the agreed screen design for every sub-phase. Elements marked "Placeholder · BL-XXXX" are built as UI only, with no backend, and the named backlog item tracks the rest.
* **Delivery:** five sub-phases, in order. Each sub-phase is one `trinary-agents` IP with its own branch, review and human acceptance. 5b and 5c both depend on 5a and may run in either order. Phase 5 is complete only when 5e is accepted.
* **Phase Exit Criteria** (verified in 5e):
  * Full browser workflow succeeds end-to-end across roles (`data_engineer` adds/syncs asset $\rightarrow$ inspects streamed logs & dbt results $\rightarrow$ `data_analyst` views updated D3 charts and queries fresh data via MCP).
  * CI passes cleanly on a pull request.

#### Phase 5a: Foundation & Access

* **Deliverables:**
  1. Next.js app shell: dark theme, icon sidebar with items shown by role, header with the heron logo. Routes follow the wireframes: `data_analyst` sees Markets and Account settings and lands on `/markets`; `data_engineer` adds Overview, Data lineage, Jobs, Custom sources and Parameters and lands on `/overview`; `super_admin` adds Users and Audit log. Pages for later sub-phases are stubs. The Phase 1 `/analytics`, `/engineering` and `/admin` pages are replaced.
  2. `openapi-typescript` generation (`src/shared/api/schema.d.ts`) + `openapi-fetch` & TanStack Query auth-aware client.
  3. Sign-in page (all roles); the login JWT stays in an `httpOnly` cookie and the backend is called server-side (D20); auth errors stay generic.
  4. Account settings (all roles): Profile (edit display name through `PATCH /api/v1/auth/me`, read-only email, change password), Access tokens (create with the token shown once, including never-expiring PATs per D22, list with search and status filter, revoke own PATs), Preferences as a placeholder (BL-0026).
  5. Hardening: request body cap with `413` on the Next.js login and proxy handlers; `Cache-Control: no-store` on authenticated responses; unexpected REST and MCP errors return a generic message with a correlation ID and log the redacted detail.
  6. GitHub Actions CI in one `ci.yml`: `ruff`, `pytest`, OpenAPI schema drift check, `eslint`, `tsc`, and `dbt parse` (secret scanning already runs from Phase 0); every Action pinned by commit SHA.
  7. Playwright browser tests, run from the integration suite against the disposable `heron-test` stack.
* **Exit Criteria:** each role signs in and sees only its own navigation; a user edits their display name and creates and revokes a PAT; CI passes on a pull request.
* **Completion note (2026-12-19):** Accepted by the human (IP-0006). The automated Exit Criteria were verified after the final change: the integration suite (882 tests) includes 16 Playwright browser tests against the disposable `heron-test` stack. They cover each role's landing page, navigation and higher-role redirects, a display name edit, and a never-expiring PAT shown once, used on `/mcp`, then revoked (`401`). Unit tests (650), ruff, eslint, `tsc --noEmit`, `pnpm build`, the OpenAPI drift check and gitleaks pass. The human watched the agent walk through the screens as `super_admin` on the development stack; `data_engineer` and `data_analyst` are not seeded there and rely on the browser tests. CI passes on PR #39 (backend, frontend, api-types, gitleaks, backlog preview). D22 was amended (optional PAT expiry, migration `0008`), and the project logo (`assets/logo-dark.svg`) replaced the wireframe heron. Follow-ups: BL-0029, BL-0030, BL-0031, BL-0032.

#### Phase 5b: Markets

* **Deliverables:**
  1. Analytics UI (`data_analyst`+): Markets overview and asset explorer.
  2. D3.js interactive candlestick, OHLCV and volume charts (zoom/brush/tooltip).
  3. Multi-asset comparison as a Compare tab under Markets, over `GET /api/v1/market/compare`.
* **Exit Criteria:** a `data_analyst` explores an asset's charts and compares several assets in the browser.

#### Phase 5c: Data Pipeline

* **Deliverables:**
  1. Overview landing page: pipeline metrics, jobs per day, sources and open issues.
  2. Data lineage view (source to mart) with a details sidebar; model pages and source pages.
  3. Jobs (`data_engineer`+): source health, filters, paged `audit.job_runs`, polled log viewer and dbt model results; "Rebuild warehouse" and "Load N days" triggers.
  4. Asset/Mapping Registry CRUD (`data_engineer`+): add, edit and deactivate tracked assets and their source mappings, and the tracked-asset CSV import reusing the D42 validation.
  5. Placeholders: data health map and per-build row metrics (BL-0023), data checks (BL-0025), editable schedules (BL-0021), date-range loads (BL-0022), custom sources (BL-0019).
* **Exit Criteria:** a `data_engineer` triggers a load, follows its logs and dbt results, and sees fresh data in the lineage and model pages.

#### Phase 5d: Administration

* **Deliverables:**
  1. Super Admin UI (`super_admin`): Users console with search and filters, an add-user drawer, a user details drawer, and confirmation dialogs for password reset, role change and turning an account off or on.
  2. Per-user tokens: list and revoke one or all.
  3. Placeholders: reasons and revoke-all in one call (BL-0027), Audit log (BL-0028), Parameters (BL-0020).
* **Exit Criteria:** a `super_admin` adds a user, changes a role, turns an account off, and revokes another user's tokens in the browser.

#### Phase 5e: End-to-End & Acceptance

* **Deliverables:**
  1. Playwright browser tests for the cross-role workflow, run locally against the disposable test Compose stack.
  2. The manual MCP Inspector / Claude Desktop check deferred from Phase 4.
* **Exit Criteria:** every Phase 5 Exit Criterion above passes with live commands and tests.

---

### Phase 6: Trades, Portfolio PnL & OIDC/OAuth SSO *(Future Expansion)*

* **Goal:** Expand the warehouse with portfolio/trades ingestion and enterprise SSO without refactoring core foundations.
* **Deliverables:**
  1. Trades/positions source connector(s) (CSV/JSON upload and/or broker/exchange APIs) into `raw.trades_*`.
  2. `fct_trades`, `aggr_financial_daily_pnl`, PnL MCP tools (`get_daily_pnl`, `analyze_pnl_drivers`), and D3 PnL attribution visualizations.
  3. OIDC / OAuth 2.0 login flows plugging into `auth.auth_accounts`.

---

## 9. Phase Execution Protocol (For Collaborators & Coding Agents)

1. **Before starting a phase:** Read this document and inspect the current codebase state; confirm any open implementation details for that phase.
2. **During a phase:** Implement only the active phase's scope, keep database role boundaries (D17, D19) and application role boundaries strict, and add targeted tests.
3. **At phase completion:** Verify every Exit Criterion via live commands/tests and obtain the human's acceptance. Only then update the **Phase Status Summary** table and add a brief completion note under that phase.
