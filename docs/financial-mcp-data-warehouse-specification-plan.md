# Project Specification: Multi-Agent Financial Data Warehouse (MCP Platform)

## 1. Executive Summary

A containerized, multi-source financial data warehouse and analytics platform built on **PostgreSQL 17**, **dbt**, **Python (`uv`)**, and **TypeScript/React**. The platform ingests raw feeds from heterogeneous sources (REST APIs, CSVs, Google Sheets, GraphQL, Streams), transforms them through a strict 4-tier warehouse architecture (`Raw` $\rightarrow$ `Staging` $\rightarrow$ `Intermediate` $\rightarrow$ `Mart`), and serves unified domain data to both a **TypeScript/D3.js Web UI** and **AI Agents via the Model Context Protocol (MCP)**.

### Core Architectural Tenets

1. **Hybrid Source-to-Domain Architecture:** Sources remain strictly isolated by vendor (`src/sources/<vendor>/`) through ingestion and staging, then converge into unified business domains (`src/domains/<domain>/`) at the intermediate/mart, REST API, and MCP layers.
2. **Ephemeral Job Execution:** Scheduled, event-driven (DAG), and manual ETL/dbt jobs dynamically spin up isolated, short-lived Docker containers via the Docker Engine API (`docker-py`) and destroy them upon completion, enabling parallel execution without starving the core API/MCP server.
3. **Strict Role-Based Access Control (RBAC):** PostgreSQL enforces separation between write pipelines (`app_writer`), dbt transformations (`dbt_transformer`), and read-only agent/UI consumption (`mcp_reader`).

---

## 2. System Architecture

```text
+-----------------------------------------------------------------------------------+
|                               EXTERNAL DATA SOURCES                               |
|   REST APIs (CoinGecko, Yahoo)  |  CSV / Google Sheets  |  GraphQL  |  Streams    |
+-----------------------------------------------------------------------------------+
                                          |
                                          v (Scheduled / Manual / Event Trigger)
+-----------------------------------------------------------------------------------+
|                     EPHEMERAL JOB RUNNER CONTAINERS (Docker)                      |
|  [Worker Container A: CoinGecko Ingest] ---> [Worker Container B: dbt run/test]   |
+-----------------------------------------------------------------------------------+
                 | (1. Append JSONB/Raw)                   | (2-4. Transform Layers)
                 v                                         v
+-----------------------------------------------------------------------------------+
|                            POSTGRESQL 17 DATA WAREHOUSE                           |
|  +---------------+    +---------------+    +----------------+    +-------------+  |
|  |  raw.*        | -> |  staging.*    | -> | intermediate.* | -> |  mart.*     |  |
|  | (Immutable)   |    | (1:1 Clean)   |    | (Joins/Logic)  |    | (dim_/fct_) |  |
|  +---------------+    +---------------+    +----------------+    +-------------+  |
+-----------------------------------------------------------------------------------+
                                                                          |
                                     +------------------------------------+
                                     | (Read-Only via `mcp_reader` role)
                   +-----------------+-----------------+
                   v                                   v
+-----------------------------------+ +---------------------------------------------+
|       FASTAPI REST SERVER         | |              FASTMCP SERVER                 |
|  (/api/v1/* + OpenAPI 3.1 Spec)   | |   (Streamable HTTP / SSE for AI Agents)     |
+-----------------------------------+ +---------------------------------------------+
                   |                                   |
                   v                                   v
+-----------------------------------+ +---------------------------------------------+
|   FRONTEND (Next.js + D3.js)      | |          AI AGENTS (Claude, Cursor)         |
|  Unified Domains + Source Admin   | |   Unified Tools: get_price_history("BTC")   |
+-----------------------------------+ +---------------------------------------------+
```

---

## 3. Data Warehouse Layering Strategy (dbt + Postgres 17)

| Layer / Schema | Materialization | Naming Convention | Responsibility & Rules |
| :--- | :--- | :--- | :--- |
| **`raw`** | Append-only Tables (Managed by Alembic) | `raw.<source>_<entity>` | Immutable landing zone. Stores exact JSONB payloads, raw CSV rows, `ingested_at TIMESTAMPTZ`, `batch_id UUID`, and source metadata. No transformations. |
| **`staging`** | `view` (or `incremental` for massive feeds) | `stg_<source>__<entity>` | **1-to-1 per raw table.** Renames columns to snake_case, casts types (`NUMERIC(24,8)`, `TIMESTAMPTZ`), unpacks JSONB, deduplicates via `ROW_NUMBER()`, filters invalid records. **Zero joins.** |
| **`intermediate`** | `ephemeral` or `table` | `int__<domain>_<concept>` | Heavy lifting: cross-source joins, currency conversions, gap-filling/time-spine alignment, window functions, and entity resolution (mapping vendor IDs to canonical `asset_id`). |
| **`mart`** | `table` or `incremental` | `dim_`, `fct_`, `aggr_`, `brg_`, `snp_`, `obt_`, `rpt_`, `metrics_` | Final business-ready models indexed for sub-50ms reads by FastAPI and MCP tools. Includes wide One-Big-Table (`obt_`) models optimized for LLM context windows. |

### Mart Table Prefix Standards

* `dim_`: Dimension tables (`dim_assets`, `dim_dates`, `dim_sources`)
* `fct_`: Atomic fact tables (`fct_daily_prices`, `fct_trades`)
* `aggr_`: Pre-aggregated rollups (`aggr_financial_daily_pnl`)
* `obt_`: Denormalized wide tables tailored for AI agent retrieval (`obt_agent_market_summary`)
* `snp_`: Slowly Changing Dimensions Type 2 via `dbt snapshot` (`snp_asset_metadata`)

---

## 4. Orchestration & Ephemeral Container Execution

1. **`db` (Persistent):** `postgres:17-alpine` with tuned shared buffers, WAL settings, and custom `init-roles.sql`.
2. **`backend` (Persistent):** Runs FastAPI (REST + OpenAPI), FastMCP (mounted at `/mcp`), and the lightweight APScheduler/Event Coordinator. Has `/var/run/docker.sock` mounted (or via a restricted Docker socket proxy) to dispatch worker containers.
3. **`frontend` (Persistent):** Node/Next.js standalone container serving the TypeScript + Tailwind + Shadcn + D3.js UI.
4. **`job-worker-<uuid>` (Ephemeral):** Spun up dynamically using the `backend` image with a custom command override (e.g., `uv run python -m src.core.worker --task ingest --source coingecko` or `uv run dbt build --select +fct_daily_prices`). Configured with `auto_remove=True` so Docker destroys the container immediately upon exit.

### 4.2 Trigger Mechanics & DAG Chaining

1. **Scheduled Triggers:** Managed by `APScheduler` inside `backend` using cron expressions defined in each source's `schedule.py`. Spawns an ephemeral ingestion container.
2. **Manual Triggers:** User clicks **"Sync Now"** in the Web UI $\rightarrow$ `POST /api/v1/sources/{source}/trigger` $\rightarrow$ spawns ephemeral ingestion container and returns a `job_run_id`.
3. **Upstream Dependency Triggers (Event/DAG-Based):**
   * Every ephemeral job records its lifecycle (`PENDING`, `RUNNING`, `SUCCESS`, `FAILED`) in `audit.job_runs`.
   * Upon `SUCCESS` of an ingestion container, the orchestrator evaluates the dependency graph (`source` $\rightarrow$ `staging` $\rightarrow$ `intermediate` $\rightarrow$ `mart`) and automatically spawns an ephemeral `dbt build --select stg_<source>__+` container.
   * Concurrency locks (via Postgres Advisory Locks `pg_try_advisory_lock`) prevent overlapping `dbt` runs from colliding on the same downstream mart table.

---

## 5. Backend & Frontend Specifications

### 5.1 Backend (`Python 3.13+` / `uv`)

* **Framework:** `FastAPI` + `FastMCP` + `SQLAlchemy 2.0 (async)` + `asyncpg` + `dbt-postgres` + `docker` SDK.
* **Source Contract (`src/core/base_source.py`):** Every connector implements `fetch()`, `validate()`, and `load_raw()`, returning a standardized `IngestionResult(rows_inserted, batch_id, status)`.
* **MCP Server (`src/mcp_app.py`):** Connects exclusively via the `mcp_reader` Postgres connection pool. Exposes domain tools (`list_tracked_assets`, `get_price_history`, `get_daily_pnl`, `analyze_pnl_drivers`) with rich docstrings and Pydantic output schemas so agents never need to know which underlying vendor supplied the data.

### 5.2 Frontend (`TypeScript` / `pnpm` / `Next.js`)

* **UI & Visualization:** Tailwind CSS + Shadcn/UI primitives + **D3.js** (custom responsive candlestick, multi-line PnL, and volume charts with zoom/brush behaviors).
* **End-to-End Type Safety:** `openapi-typescript` generates `src/shared/api/schema.d.ts` directly from FastAPI's `/openapi.json`. CI fails if backend Pydantic schemas drift from frontend TypeScript types.
* **Feature Alignment:**
  * `features/assets`, `features/market-prices`, `features/performance`: Consume unified mart endpoints.
  * `features/sources`: Admin dashboard displaying `audit.job_runs` telemetry, ephemeral container logs, connector health badges, and manual trigger buttons.

---

## 6. Phased Implementation Roadmap

### Phase 0: Monorepo Scaffolding & Infrastructure Baseline (Current Focus)

* **Goal:** Establish the exact Hybrid Source-to-Domain folder hierarchy, Docker Compose stack (Postgres 17, Backend, Frontend), Postgres RBAC roles (`app_writer`, `dbt_transformer`, `mcp_reader`), `uv` workspace, `dbt` project configuration, and `pnpm` Next.js + Tailwind + Shadcn + D3.js boilerplate.
* **Exit Criteria:** `docker compose up` starts all 3 core containers cleanly; `dbt debug` succeeds against Postgres 17; `GET /api/v1/health` returns `200 OK`; Next.js renders the shell layout.

### Phase 1: Raw Landing Zone, Alembic DDL & Ephemeral Worker Engine

* **Goal:** Create Alembic migrations for `raw` and `audit` schemas. Build `BaseSource`, the `SourceRegistry`, and the Docker-based ephemeral container runner (`orchestrator.py`) with Postgres advisory locking and DAG event chaining.
* **Exit Criteria:** Triggering `POST /api/v1/sources/coingecko/trigger` spawns a temporary Docker container, fetches live data into `raw.coingecko_market_chart`, logs the run in `audit.job_runs`, and self-destructs.

### Phase 2: dbt Staging, Intermediate & Mart Models

* **Goal:** Implement source-isolated staging models (`stg_coingecko__*`, `stg_yahoo__*`), shared macros, cross-source intermediate entity resolution (`int__unified_asset_prices`), and indexed mart models (`dim_assets`, `fct_daily_prices`, `aggr_financial_daily_pnl`, `obt_agent_market_summary`).
* **Exit Criteria:** Completing a raw ingestion job automatically triggers an ephemeral `dbt build` container that populates `mart.*` tables and passes `dbt test` (uniqueness, not-null, referential integrity).

### Phase 3: Unified Domain REST API & FastMCP Agent Server

* **Goal:** Build async repositories and FastAPI routers for `assets`, `market_prices`, and `performance`. Implement FastMCP tools backed by `mcp_reader` and verify multi-agent concurrent queries.
* **Exit Criteria:** Claude Desktop / MCP Inspector connects to `/mcp`, discovers unified domain tools, and queries cross-source financial metrics without write privileges.

### Phase 4: TypeScript Web UI, D3.js Visualizations & CI/CD

* **Goal:** Generate OpenAPI types, build D3.js interactive financial charts (candlesticks, PnL attribution), build the Source Admin health & trigger UI, and configure GitHub Actions (`backend-ci.yml`, `frontend-ci.yml`).
* **Exit Criteria:** Full end-to-end flow: user clicks "Sync Now" in UI $\rightarrow$ ephemeral ingestion container runs $\rightarrow$ ephemeral dbt container updates marts $\rightarrow$ D3.js charts and MCP agent responses reflect fresh data.

---

## 7. Phase-0 Execution Checklist & Starter Blueprint

Execute the following steps to scaffold the Phase-0 repository:

### Step 1: Initialize Directory Tree

```bash
mkdir -p financial-mcp-platform/{.github/workflows,docker/postgres}
mkdir -p financial-mcp-platform/backend/{alembic/versions,tests/sources,tests/domains}
mkdir -p financial-mcp-platform/backend/src/{core,shared_dbt/macros,shared_dbt/intermediate,sources/coingecko/dbt,sources/yahoo_finance/dbt,domains/assets/dbt,domains/market_prices/dbt,domains/performance/dbt}
mkdir -p financial-mcp-platform/frontend/src/{shared/api,shared/components,shared/lib,features/assets/{api,components},features/market-prices/{api,components},features/performance/{api,components},features/sources/{api,components,providers/coingecko,providers/yahoo-finance},app/assets/\[symbol\],app/performance,app/settings/sources}
```

### Step 2: Database Roles & Schemas (`docker/postgres/init-roles.sql`)

```sql
-- Create Schemas
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS intermediate;
CREATE SCHEMA IF NOT EXISTS mart;
CREATE SCHEMA IF NOT EXISTS audit;

-- Create Roles
CREATE ROLE app_writer WITH LOGIN PASSWORD 'writer_dev_pass';
CREATE ROLE dbt_transformer WITH LOGIN PASSWORD 'dbt_dev_pass';
CREATE ROLE mcp_reader WITH LOGIN PASSWORD 'reader_dev_pass';

-- Permissions: app_writer (Ingestion & Audit)
GRANT USAGE, CREATE ON SCHEMA raw, audit TO app_writer;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA raw, audit TO app_writer;
ALTER DEFAULT PRIVILEGES IN SCHEMA raw, audit GRANT ALL ON TABLES TO app_writer;

-- Permissions: dbt_transformer (Reads raw, builds staging/intermediate/mart)
GRANT USAGE ON SCHEMA raw TO dbt_transformer;
GRANT SELECT ON ALL TABLES IN SCHEMA raw TO dbt_transformer;
ALTER DEFAULT PRIVILEGES IN SCHEMA raw GRANT SELECT ON TABLES TO dbt_transformer;
GRANT USAGE, CREATE ON SCHEMA staging, intermediate, mart TO dbt_transformer;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA staging, intermediate, mart TO dbt_transformer;
ALTER DEFAULT PRIVILEGES IN SCHEMA staging, intermediate, mart GRANT ALL ON TABLES TO dbt_transformer;

-- Permissions: mcp_reader (Strictly Read-Only on Mart)
GRANT USAGE ON SCHEMA mart TO mcp_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA mart TO mcp_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA mart GRANT SELECT ON TABLES TO mcp_reader;
```

### Step 3: Co-located dbt Configuration (`backend/dbt_project.yml`)

```yaml
name: 'financial_dw'
version: '1.0.0'
config-version: 2

profile: 'financial_dw'

# Point dbt directly into src/ so staging lives inside sources/ and marts live inside domains/
model-paths: ["src"]
macro-paths: ["src/shared_dbt/macros"]
target-path: "target"
clean-targets: ["target", "dbt_packages"]

models:
  financial_dw:
    shared_dbt:
      intermediate:
        +schema: intermediate
        +materialized: table
    sources:
      +schema: staging
      +materialized: view
    domains:
      +schema: mart
      +materialized: table
```

### Step 4: Initialize Workspaces (`uv` & `pnpm`)

```bash
# Backend initialization
cd financial-mcp-platform/backend
uv init --python 3.13
uv add fastapi uvicorn[standard] fastmcp sqlalchemy[asyncio] asyncpg alembic pydantic-settings httpx docker apscheduler dbt-postgres
uv add --dev pytest pytest-asyncio ruff

# Frontend initialization
cd ../frontend
pnpm create next-app@latest . --typescript --tailwind --eslint --app --src-dir --import-alias "@/*"
pnpm add d3 @tanstack/react-query openapi-fetch lucide-react
pnpm add -D @types/d3 openapi-typescript
pnpm dlx shadcn@latest init -d
```

### Step 5: Persistent Container Stack (`docker-compose.yml`)

```yaml
services:
  db:
    image: postgres:17-alpine
    container_name: fin_mcp_db
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: postgres_root_pass
      POSTGRES_DB: financial_dw
    ports:
      - "5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./docker/postgres/init-roles.sql:/docker-entrypoint-initdb.d/01-init-roles.sql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres -d financial_dw"]
      interval: 5s
      timeout: 5s
      retries: 5

  backend:
    build:
      context: .
      dockerfile: docker/backend.Dockerfile
    image: fin-mcp-backend:latest # Reused by ephemeral job containers
    container_name: fin_mcp_backend
    env_file: ./backend/.env
    environment:
      WORKER_IMAGE_NAME: fin-mcp-backend:latest
      DOCKER_NETWORK_NAME: financial-mcp-platform_default
    ports:
      - "8000:8000"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock # Enables ephemeral container spawning
    depends_on:
      db:
        condition: service_healthy

  frontend:
    build:
      context: .
      dockerfile: docker/frontend.Dockerfile
    container_name: fin_mcp_frontend
    environment:
      NEXT_PUBLIC_API_URL: http://localhost:8000
    ports:
      - "3000:3000"
    depends_on:
      - backend

volumes:
  pgdata:
```