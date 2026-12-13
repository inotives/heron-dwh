# Heron DWH — Project Specification & Phased Execution Plan

> **Document Role:** Living canonical architecture specification and phased execution tracker for `heron-dwh`. Update the Phase Tracker and phase notes as each phase is designed, implemented, and verified.
>
> **Initial Draft Reference:** [financial-mcp-data-warehouse-specification-plan.md](file:///Users/inotives/workspaces/inotives/heron-dwh/docs/financial-mcp-data-warehouse-specification-plan.md) (preserved as initial reference; Section 7 starter snippets are non-binding and must be adapted to current context during implementation).

---

## 1. Executive Summary & Core Architectural Tenets

**Heron DWH** is a containerized, multi-source financial data warehouse and analytics platform built on **PostgreSQL 17**, **dbt**, **Python 3.13+ (`uv`)**, **FastAPI**, **FastMCP**, and **Next.js / TypeScript / D3.js**. It ingests market feeds from heterogeneous sources, transforms them through a strict 4-tier warehouse pipeline (`raw` $\rightarrow$ `staging` $\rightarrow$ `intermediate` $\rightarrow$ `mart`), enforces role-based access control at both the application and database layers, and serves unified domain data to a D3.js web workbench and AI agents via the Model Context Protocol (MCP).

### Core Tenets

1. **Hybrid Source-to-Domain Architecture:** Ingestion and staging remain strictly isolated per vendor (`src/sources/<vendor>/`), then converge into unified business domains (`src/domains/<domain>/`) at the intermediate/mart, REST API, and MCP layers.
2. **DB-Backed Asset & Entity Resolution Registry:** Tracked assets and vendor symbol mappings live in a PostgreSQL registry managed via API/UI and consumed dynamically by connectors and dbt intermediate models.
3. **Ephemeral Job Execution via Socket Proxy:** Scheduled, manual, and DAG-triggered ETL/dbt jobs run inside short-lived Docker containers spawned through a restricted `docker-socket-proxy` so heavy workloads never starve the core API/MCP server.
4. **Dual-Layer RBAC (App + Postgres):**
   * **Application RBAC:** `super_admin`, `data_engineer`, and `data_analyst` enforced via `Authorization: Bearer <token>` across REST, Web UI, and `/mcp`.
   * **Database RBAC:** Strict separation between `app_writer` (ingestion, audit, auth, registry), `dbt_transformer` (warehouse builds), and `mcp_reader` (read-only on `mart.*`).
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
| **D10** | **Repo & UI Networking** | Scaffold directly at `heron-dwh/` root; separate `INTERNAL_API_URL` (`http://backend:8000`) from `NEXT_PUBLIC_API_URL` (`http://localhost:8000`). | Keeps workspace flat and ensures both Next.js SSR and browser requests resolve cleanly in Docker Compose. |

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
|  [Worker A: Source Ingest (app_writer)] ---> [Worker B: dbt build (dbt_transformer)]|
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
2. **`docker-proxy` (`tecnativa/docker-socket-proxy`):** Exposes restricted Docker Engine endpoints (`CONTAINERS`, `IMAGES`, `NETWORKS`, `POST=1`) over internal Docker network to `backend`.
3. **`backend` (`fin-mcp-backend:latest`, pinned `uvicorn --workers 1`):** Serves FastAPI REST (`/api/v1/*`), FastMCP (`/mcp`), `APScheduler`, and the ephemeral container/DAG orchestrator.
4. **`frontend` (Next.js standalone):** Serves the Tailwind + Shadcn + D3.js application using `INTERNAL_API_URL` for SSR and `NEXT_PUBLIC_API_URL` for client requests.
5. **`job-worker-<uuid>` (Ephemeral):** Reuses `fin-mcp-backend:latest` with command overrides (`ingest` or `dbt build`), optional `DEV_WORKSPACE_PATH` bind-mount in dev, and explicit orchestrator log capture + cleanup.

---

## 4. Authentication, Authorization & Identity Model

### 4.1 Identity Schema (`auth` schema)

Designed to support local email/password immediately while allowing OIDC and OAuth providers to attach cleanly later without changing `user_id` foreign keys:

* **`auth.users`**: `id (UUID PK)`, `email (UNIQUE, indexed)`, `display_name`, `role (ENUM: super_admin | data_engineer | data_analyst)`, `is_active (BOOLEAN)`, `created_at`, `updated_at`.
* **`auth.auth_accounts`**: `id (UUID PK)`, `user_id (FK -> auth.users.id)`, `provider (TEXT: 'local' | 'oidc' | 'oauth_*')`, `provider_subject (TEXT, e.g., email or OIDC sub)`, `password_hash (TEXT, nullable for external IdPs)`, `metadata (JSONB)`, `created_at`, `updated_at`, with unique constraint on `(provider, provider_subject)`.

### 4.2 Token Transport & Verification

* Standard `Authorization: Bearer <token>` header for **Web UI**, **REST API**, and **MCP (`/mcp`)** connections.
* Local login via `POST /api/v1/auth/login` (`email` + `password`) issues a signed Bearer JWT containing `sub` (`user_id`), `role`, `iat`, `exp` (with configurable TTL; optional long-lived Personal Access Tokens can be added cleanly in Phase 1 or 4 if needed for persistent MCP clients).
* Every authenticated request validates signature/expiration and checks `is_active` (or cached/DB user state) before resolving role dependencies.

### 4.3 Application RBAC & DB Pool Mapping

| Capability | `super_admin` | `data_engineer` | `data_analyst` | Backing DB Pool |
| :--- | :---: | :---: | :---: | :--- |
| Query unified domain APIs (`/assets`, `/market-prices`, `/market-summary`) | Yes | Yes | Yes | `mcp_reader` |
| Connect & call FastMCP tools (`/mcp`) | Yes | Yes | Yes | `mcp_reader` |
| View Analytics & D3.js charts in UI | Yes | Yes | Yes | `mcp_reader` |
| Manage tracked assets & vendor mappings (`config.*`) | Yes | Yes | No (`403`) | `app_writer` |
| Trigger/schedule ingestion & dbt jobs; view `audit.job_runs` & logs | Yes | Yes | No (`403`) | `app_writer` |
| Manage users & roles (`/api/v1/admin/users`) | Yes | No (`403`) | No (`403`) | `app_writer` |

### 4.4 Idempotent User Seeding

A startup/CLI seed routine creates **1 account per role** idempotently (updating nothing if email already exists):
* **`super_admin`** (mandatory — configured via `SEED_SUPERADMIN_EMAIL` / `SEED_SUPERADMIN_PASSWORD`).
* **`data_engineer`** (1 default seed account via env vars for dev/QA).
* **`data_analyst`** (1 default seed account via env vars for dev/QA).

---

## 5. Database & Warehouse Architecture (PostgreSQL 17 + dbt)

### 5.1 Schemas & Postgres Roles

* **Schemas:** `auth`, `config`, `audit`, `raw`, `staging`, `intermediate`, `mart`.
* **Postgres Roles:**
  * `app_writer`: Read/write on `auth`, `config`, `audit`, `raw`. Cannot mutate `staging`/`intermediate`/`mart`.
  * `dbt_transformer`: `SELECT` on `raw` and `config`; full create/write privileges on `staging`, `intermediate`, `mart`.
  * `mcp_reader`: Strictly `SELECT` on `mart` only, hardened with `default_transaction_read_only = on` and a conservative `statement_timeout`.
* **Privilege Invariant:** `init-roles.sql` (and any schema migrations) must declare `ALTER DEFAULT PRIVILEGES FOR ROLE app_writer ...` and `ALTER DEFAULT PRIVILEGES FOR ROLE dbt_transformer ...` (including sequences) so tables created later by Alembic or dbt inherit the correct cross-role grants automatically.

### 5.2 4-Tier dbt Layering

| Layer / Schema | Materialization | Naming Convention | Rules & Responsibilities |
| :--- | :--- | :--- | :--- |
| **`raw`** | Append-only tables (Alembic) | `raw.<source>_<entity>` | Immutable landing zone (`JSONB` payload, `ingested_at TIMESTAMPTZ`, `batch_id UUID`, source metadata). |
| **`staging`** | `view` (or `incremental`) | `stg_<source>__<entity>` | 1:1 per raw table. Unpacks JSONB, renames to `snake_case`, casts to `NUMERIC(24,8)` & UTC `TIMESTAMPTZ`, deduplicates via `ROW_NUMBER()`. Zero cross-source joins. |
| **`intermediate`** | `table` or `ephemeral` | `int__<domain>_<concept>` | Cross-source joins, entity resolution via `config.asset_source_mappings`, source priority/fallback, time-spine alignment. |
| **`mart`** | `table` or `incremental` | `dim_`, `fct_`, `snp_`, `obt_` | Indexed business-ready models (`dim_assets`, `dim_sources`, `dim_dates`, `fct_daily_prices`, `snp_asset_metadata`, `obt_agent_market_summary`) tuned for sub-50ms reads. |

* **dbt Configuration Invariants:**
  * Custom `generate_schema_name` macro so `+schema: staging|intermediate|mart` targets exact schemas rather than `public_staging`.
  * Explicit `model-paths`, `macro-paths`, `snapshot-paths`, `seed-paths`, and `test-paths` in `backend/dbt_project.yml`.

### 5.3 DB-Backed Asset & Entity Resolution Registry (`config` schema)

* **`config.tracked_assets`**: `id (UUID PK)`, `symbol` (e.g. `BTC`, `AAPL`), `name`, `asset_class` (`crypto` | `equity` | `etf`), `base_currency` (`USD`), `is_active`, `metadata (JSONB)`, `created_at`, `updated_at`.
* **`config.asset_source_mappings`**: `id (UUID PK)`, `asset_id (FK -> config.tracked_assets.id)`, `source_name` (`coingecko` | `yahoo_finance`), `external_id` (`bitcoin`, `BTC-USD`), `priority (INT)`, `is_active`, `created_at`, `updated_at`.
* **Idempotent Starter Seed:** `BTC` (`coingecko:bitcoin`, `yahoo_finance:BTC-USD`), `ETH` (`coingecko:ethereum`, `yahoo_finance:ETH-USD`), `AAPL` (`yahoo_finance:AAPL`), and `SPY` (`yahoo_finance:SPY`).

---

## 6. Ephemeral Worker Engine & DAG Orchestration

1. **Container Spawning (`orchestrator.py`):**
   * Connects to `docker-proxy` via `DOCKER_HOST`.
   * Spawns containers with `auto_remove=False` and labels `heron.managed=true`, `heron.job_run_id=<uuid>`, `heron.job_type=ingest|dbt`.
   * In dev, attaches bind-mounts when `DEV_WORKSPACE_PATH` is set; in prod/CI, runs strictly from the baked image.
2. **Log Streaming & Cleanup:**
   * Async orchestrator task streams container `stdout`/`stderr` into `audit.job_runs` (or chunked `audit.job_logs`), records exit code, parses dbt `target/run_results.json` summary into `audit.job_runs.metadata` for dbt jobs, and always removes the container in a `finally:` block.
3. **Orphan Recovery:**
   * On `backend` startup, query `audit.job_runs` where `status IN ('PENDING', 'RUNNING')` and reconcile against live Docker containers labeled `heron.managed=true`: re-attach monitoring if alive, or mark `FAILED` (`reason: orchestrator_restarted_or_container_lost`) if missing.
4. **Coalescing DAG Queue & Locking:**
   * `APScheduler` and the orchestrator run inside `backend` pinned to `uvicorn --workers 1` and guarded by a Postgres coordinator advisory lock.
   * When an ingestion job reaches `SUCCESS`, it enqueues a downstream `dbt build` request into a coalescing queue (1 active dbt run + at most 1 pending coalesced run) protected by a session-held `pg_advisory_lock` inside the orchestrator/worker so concurrent source completions never collide or silently drop a warehouse refresh.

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
│   │   └── init-roles.sql
│   ├── backend.Dockerfile
│   └── frontend.Dockerfile
├── docker-compose.yml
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
│       │   └── market_prices/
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

* **Backend (`Python 3.13+` / `uv`):** `FastAPI`, `FastMCP`, `SQLAlchemy 2.0 (async)`, `asyncpg`, `Alembic`, `pydantic-settings`, `httpx`, `docker`, `APScheduler`, `dbt-postgres`, `pyjwt` / `pwdlib` (argon2).
* **Frontend (`TypeScript` / `pnpm` / `Next.js`):** `Tailwind CSS`, `Shadcn/UI`, `D3.js`, `@tanstack/react-query`, `openapi-fetch`, `openapi-typescript`. CI validates `schema.d.ts` matches FastAPI's `/openapi.json`.

---

## 8. Phased Implementation Plan & Living Progress Tracker

> **How to use this tracker:** Before starting a phase, review its deliverables and constraints. When a phase finishes, update its status, completion date, and verification notes directly in the table and phase log below.

### Phase Status Summary

| Phase | Name | Status | Target Focus | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | Monorepo Scaffolding & Infrastructure Baseline | `Not Started` | Docker Compose, Postgres RBAC, `uv`, `dbt`, Next.js shell | — |
| **Phase 1** | Core Auth, Extensible Identity & Application RBAC | `Not Started` | Bearer auth, `users`/`auth_accounts`, 3 roles, seed users, `/mcp` auth | — |
| **Phase 2** | DB Asset Registry, Raw Zone & Ephemeral Worker Engine | `Not Started` | `audit.job_runs`, `config` registry, `raw.*`, connectors, `docker-proxy` runner | — |
| **Phase 3** | 4-Tier dbt Warehouse Layering & DAG Chaining | `Not Started` | `staging`/`intermediate`/`mart` models, `dbt test`, coalescing DAG trigger | — |
| **Phase 4** | Unified Domain REST API & FastMCP Agent Server | `Not Started` | `mcp_reader` repos, domain REST endpoints, FastMCP tools | — |
| **Phase 5** | Frontend UI, D3.js Charts, Admin Consoles & CI/CD | `Not Started` | OpenAPI types, D3 charts, Engineering & User Admin UIs, GitHub Actions | — |
| **Phase 6** | Trades, Portfolio PnL & OIDC/OAuth SSO *(Future)* | `Deferred` | Trades source, `fct_trades`, `aggr_financial_daily_pnl`, OIDC/OAuth | — |

---

### Phase 0: Monorepo Scaffolding & Infrastructure Baseline

* **Goal:** Establish the `heron-dwh/` monorepo layout, 4-service Docker Compose baseline, Postgres 17 schemas and RBAC roles, `uv` backend with dual DB engines, `dbt` configuration, and `pnpm` Next.js shell.
* **Deliverables:**
  1. `docker-compose.yml` with `db` (`postgres:17-alpine`), `docker-proxy` (`tecnativa/docker-socket-proxy`), `backend` (`uvicorn --workers 1`), and `frontend`.
  2. `docker/postgres/init-roles.sql` creating schemas (`auth`, `config`, `audit`, `raw`, `staging`, `intermediate`, `mart`) and roles (`app_writer`, `dbt_transformer`, `mcp_reader` with `FOR ROLE` default privileges, `default_transaction_read_only = on`, and `statement_timeout`).
  3. Backend `uv` workspace with `pydantic-settings`, dual async SQLAlchemy engines (`app_writer` & `mcp_reader`), Alembic config, and `GET /api/v1/health` (checking both DB pools).
  4. `backend/dbt_project.yml` + `profiles.yml` + custom `generate_schema_name` macro.
  5. Frontend `pnpm` Next.js + Tailwind + Shadcn + D3.js boilerplate configured with `INTERNAL_API_URL` and `NEXT_PUBLIC_API_URL`.
* **Exit Criteria:**
  * `docker compose up` starts `db`, `docker-proxy`, `backend`, and `frontend` cleanly.
  * `dbt debug` passes using `dbt_transformer`.
  * Automated DB check proves `mcp_reader` cannot write or read `raw`/`auth`.
  * `GET /api/v1/health` returns `200 OK`; frontend renders the base shell.

---

### Phase 1: Core Auth, Extensible Identity & Application RBAC

* **Goal:** Implement Bearer token authentication, extensible `users` + `auth_accounts` identity tables, 3-role RBAC enforcement across REST, `/mcp`, and Frontend, and idempotent 3-role seeding.
* **Deliverables:**
  1. Alembic migration for `auth.users` and `auth.auth_accounts` (`provider='local'`, OIDC/OAuth-ready structure).
  2. Password hashing (`argon2`) and Bearer JWT issuance/verification (`POST /api/v1/auth/login`, `GET /api/v1/auth/me`).
  3. FastAPI dependency guards (`require_roles("super_admin")`, `require_roles("super_admin", "data_engineer")`, etc.) and Bearer auth middleware protecting `/mcp`.
  4. `super_admin` user management endpoints (`GET/POST/PATCH /api/v1/admin/users`).
  5. Idempotent CLI/startup seed creating 1 `super_admin` (mandatory), 1 `data_engineer`, and 1 `data_analyst`.
  6. Frontend login page, token storage/interceptor, and role-aware route/menu gating.
* **Exit Criteria:**
  * All 3 seeded accounts can log in and receive valid Bearer tokens.
  * `data_analyst` gets `403` on engineering/admin endpoints; `data_engineer` gets `403` on user admin endpoints.
  * `/mcp` rejects missing/invalid tokens with `401` and accepts valid Bearer tokens.
  * Integration tests cover auth, role enforcement, and idempotent seeding.

---

### Phase 2: DB Asset Registry, Raw Landing Zone & Ephemeral Worker Engine

* **Goal:** Build the DB-backed tracked asset registry, `audit` & `raw` migrations, `BaseSource` connectors (`coingecko`, `yahoo_finance`), and the `docker-proxy`-backed ephemeral container orchestrator.
* **Deliverables:**
  1. Alembic migrations for `audit.job_runs` (status, container metadata, streamed logs, JSONB metadata), `config.tracked_assets`, `config.asset_source_mappings`, and `raw.*` tables (`raw.coingecko_market_chart`, `raw.yahoo_finance_ohlcv`).
  2. Idempotent starter asset seed (`BTC`, `ETH`, `AAPL`, `SPY` with vendor mappings).
  3. Asset & Mapping CRUD endpoints (`data_engineer`+ via `app_writer`).
  4. `BaseSource` contract (`fetch()`, `validate()`, `load_raw()`), `SourceRegistry`, and `coingecko` + `yahoo_finance` connectors reading active mappings from `config.*`.
  5. `orchestrator.py` + `worker.py` entrypoint:
     * Spawns labeled containers via `docker-proxy` (`auto_remove=False`).
     * Streams stdout/stderr into `audit.job_runs` and removes containers in `finally:`.
     * Startup orphan reconciliation + coordinator advisory lock + `APScheduler` + `DEV_WORKSPACE_PATH` dev bind-mount support.
  6. Trigger & job telemetry endpoints (`POST /api/v1/sources/{source}/trigger`, `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}/logs`) restricted to `data_engineer`+.
* **Exit Criteria:**
  * `data_engineer` triggers CoinGecko or Yahoo ingestion $\rightarrow$ ephemeral container starts via `docker-proxy`, pulls active DB-mapped assets, appends into `raw.*`, persists logs in `audit.job_runs`, and self-cleans.
  * Simulated backend restart reconciles orphaned `RUNNING` jobs cleanly.

---

### Phase 3: 4-Tier dbt Warehouse Layering & Automated DAG Chaining

* **Goal:** Implement source-isolated staging models, cross-source entity resolution in intermediate, indexed market-data marts, dbt tests/snapshots, and automated coalescing DAG chaining from ingestion to `dbt build`.
* **Deliverables:**
  1. Staging models: `stg_coingecko__market_chart` and `stg_yahoo_finance__ohlcv` (JSONB unpack, `NUMERIC(24,8)`, UTC timestamps, deduplication, zero joins).
  2. Shared macros, `dim_dates` spine, and `int__unified_asset_prices` joining staging feeds with `config.asset_source_mappings` + priority resolution.
  3. Snapshot `snp_asset_metadata` and marts `dim_assets`, `dim_sources`, `fct_daily_prices`, `obt_agent_market_summary` with indexes and schema tests (`not_null`, `unique`, `relationships`, freshness).
  4. Coalescing DAG trigger (`ingestion SUCCESS` $\rightarrow$ `pg_advisory_lock` $\rightarrow$ ephemeral `dbt build`) capturing `target/run_results.json` summary into `audit.job_runs.metadata`.
* **Exit Criteria:**
  * Completing an ingestion run automatically triggers an ephemeral `dbt build` container that populates `mart.*` and passes `dbt test`.
  * Concurrent ingestion completions coalesce without dropping a dbt refresh.
  * `mcp_reader` can query `mart.*` and remains blocked from `raw`/`staging`/`intermediate`.

---

### Phase 4: Unified Domain REST API & FastMCP Agent Server

* **Goal:** Expose unified domain data through `mcp_reader`-backed FastAPI endpoints and FastMCP tools with strict Bearer auth (`data_analyst`+).
* **Deliverables:**
  1. Async read repositories bound strictly to the `mcp_reader` engine.
  2. Domain REST routers: `/api/v1/assets`, `/api/v1/market-prices`, `/api/v1/market-summary` (available to `data_analyst`, `data_engineer`, `super_admin`).
  3. FastMCP server (`src/mcp_app.py` mounted at `/mcp`) with rich tool descriptions and Pydantic output schemas: `list_tracked_assets`, `get_price_history`, `get_market_summary`, `compare_assets`.
  4. Automated tests verifying RBAC access, MCP tool execution, and read-only DB enforcement.
* **Exit Criteria:**
  * MCP Inspector / Claude Desktop authenticates to `/mcp` with a `data_analyst` Bearer token, discovers all tools, and retrieves cross-source market analytics with zero write permissions.

---

### Phase 5: Frontend UI, D3.js Visualizations, Admin Consoles & CI/CD

* **Goal:** Deliver the typed Next.js + D3.js analytics workbench, Data Engineering & Super Admin consoles, and automated CI checks.
* **Deliverables:**
  1. `openapi-typescript` generation (`src/shared/api/schema.d.ts`) + `openapi-fetch` & TanStack Query auth-aware client.
  2. Analytics UI (`data_analyst`+): Asset explorer and D3.js interactive candlestick, OHLCV, volume, and multi-asset comparison charts (zoom/brush/tooltip).
  3. Data Engineering UI (`data_engineer`+): Source health badges, manual "Sync Now" triggers, `audit.job_runs` streamed log viewer + dbt model results, and Asset/Mapping Registry CRUD.
  4. Super Admin UI (`super_admin`): User & role management console.
  5. GitHub Actions CI (`backend-ci.yml`, `frontend-ci.yml`): `ruff`, `pytest`, OpenAPI schema drift check, `eslint`, `tsc`, and `dbt compile` / lint.
* **Exit Criteria:**
  * Full browser workflow succeeds end-to-end across roles (`data_engineer` adds/syncs asset $\rightarrow$ inspects streamed logs & dbt results $\rightarrow$ `data_analyst` views updated D3 charts and queries fresh data via MCP).
  * CI passes cleanly on a pull request.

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
2. **During a phase:** Implement only the active phase's scope, keep `app_writer` vs `mcp_reader` and application role boundaries strict, and add targeted tests.
3. **At phase completion:** Verify every Exit Criterion via live commands/tests, then update the **Phase Status Summary** table and add a brief completion note under that phase.
