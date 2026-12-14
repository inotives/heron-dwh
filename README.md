<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.svg">
    <img alt="heron-dwh logo" src="assets/logo-dark.svg" width="160">
  </picture>
</p>

<h1 align="center">heron-dwh</h1>

<p align="center">
  A containerized, multi-source financial data warehouse and MCP analytics platform built on PostgreSQL 17, dbt, FastAPI, FastMCP, and Next.js / D3.js.
</p>

<p align="center">
  <img alt="Warehouse: PostgreSQL 17 + dbt" src="https://img.shields.io/badge/warehouse-PostgreSQL%2017%20%2B%20dbt-white?style=for-the-badge&labelColor=000000">
  <img alt="Backend: Python 3.14 + FastMCP" src="https://img.shields.io/badge/backend-Python%203.14%20%2B%20FastMCP-white?style=for-the-badge&labelColor=000000">
  <img alt="Frontend: Next.js + D3.js" src="https://img.shields.io/badge/frontend-Next.js%20%2B%20D3.js-white?style=for-the-badge&labelColor=000000">
</p>

<p align="center">
  <a href="docs/heron-dwh-specification-and-plan.md">Specification & Plan</a>
  ·
  <a href="docs/heron-dwh-specification-and-plan.md#3-system-architecture--runtime-topology">Architecture</a>
  ·
  <a href="docs/heron-dwh-specification-and-plan.md#8-phased-implementation-plan--living-progress-tracker">Phases</a>
  ·
  <a href="docs/financial-mcp-data-warehouse-specification-plan.md">Initial Draft</a>
  ·
  <a href="AGENTS.md">Agent Guide</a>
</p>

---

## Philosophy

heron-dwh is a simple data warehouse and ELT tool for small- to medium-scale workloads. It is for teams and individuals who want a reliable pipeline without running a data platform.

It grew out of hands-on use of Airflow, Dagster, and Prefect. Each does some things very well, and each brings costs a small setup does not need. No single tool fit, so heron-dwh keeps the parts that earn their place and leaves out the rest.

**Keep resources small.**

- One PostgreSQL 17 database is both the warehouse and the run metadata store. There is no separate metadata database, message broker, or worker cluster.
- One long-running backend schedules jobs, orchestrates them, and serves the API and UI data.
- Jobs run in short-lived containers that exit when they finish, so an idle stack costs little.
- The whole stack runs with `docker compose up` on one machine.

**Keep the good parts of a full orchestrator.**

- **Parallel processing:** each ingestion job runs in its own container, so independent sources can load at the same time. dbt builds independent models in parallel threads.
- **Dependency-aware runs:** a successful load triggers the downstream `dbt build`. Concurrent loads coalesce into one refresh, so no refresh is skipped and none runs twice.
- **Observability:** every run records its status, exit code, and logs in `audit.*`, visible in the UI.
- **Isolation:** each job gets only the credentials, network access, and CPU/memory limits it needs.

**Leave out what small setups pay for but rarely use.**

- No DAG framework to learn. A pipeline is a source connector plus dbt models, and dbt's own graph orders the transformations.
- No always-on worker pool, executor, or queue service to size and maintain.

**Know the limit.** heron-dwh targets a single host and a single Postgres. When a workload outgrows that, a distributed orchestrator is the better tool.

## What It Is

heron-dwh is a multi-source financial data warehouse and analytics workbench. It ingests market data from external vendors into PostgreSQL 17, transforms it through a strict 4-tier dbt pipeline (`raw` -> `staging` -> `intermediate` -> `mart`), and serves unified domain data to both an interactive D3.js web UI and AI agents over the Model Context Protocol (MCP).

- **Hybrid Source-to-Domain Architecture:** Connectors and staging models remain isolated per vendor (`sources/<vendor>/`), then converge into unified business domains (`domains/<domain>/`) across intermediate/mart models, REST endpoints, and MCP tools.
- **DB-Backed Asset & Entity Resolution Registry:** Tracked assets and vendor symbol mappings (`config.*`, seeded with `BTC`, `ETH`, `AAPL`, `SPY`) are managed via API/UI and read dynamically by both ingestion jobs and dbt models.
- **Ephemeral Job Execution via Socket Proxy:** Scheduled (`APScheduler`), manual, and coalesced DAG-triggered jobs run inside short-lived Docker containers launched through `docker-socket-proxy` with streamed audit logs, dbt `run_results.json` capture, and startup orphan reconciliation.
- **Dual-Layer RBAC:** Application roles (`super_admin`, `data_engineer`, `data_analyst`) authenticate with `Authorization: Bearer <token>` over an extensible `users` + `auth_accounts` schema (OIDC/OAuth-ready), backed by least-privilege PostgreSQL roles (`migrator`, `app_writer`, `ingest_writer`, `dbt_transformer`, read-only `mcp_reader`).
- **End-to-End Type Safety:** FastAPI's OpenAPI schema drives generated TypeScript client types (`openapi-typescript` + `openapi-fetch`) for the Next.js, Tailwind, Shadcn/UI, and D3.js frontend.

For current progress, see the [Phase Status Summary](docs/heron-dwh-specification-and-plan.md#phase-status-summary).

## Repository Layout

```text
heron-dwh/
├── docs/               # Canonical specification, phase tracker, and initial draft
├── docker/             # Postgres RBAC init scripts and service Dockerfiles
├── backend/            # Python (uv) FastAPI, FastMCP, Alembic, dbt, workers
├── frontend/           # TypeScript (pnpm) Next.js + Tailwind + Shadcn + D3.js
└── docker-compose.yml  # Persistent stack: db, docker-proxy, backend, frontend
```

## Development

### Prerequisites

- Docker Engine 28 or newer with the Docker Compose plugin (`docker compose`). The internal `docker` and `data` networks use the bridge option `com.docker.network.bridge.gateway_mode_ipv4: isolated` (D18). Older engines may ignore it silently. The isolation is verified on OrbStack only; run the integration suite (below) to confirm it on your host.
- [uv](https://docs.astral.sh/uv/) for the backend. `uv sync` installs Python 3.14 from `backend/.python-version`.
- Node 24 and pnpm. `corepack enable` installs the pnpm version pinned in `frontend/package.json` (`packageManager`).

### Run the stack

```sh
cp .env.example .env    # then replace every change-me value
docker compose up -d --build
```

`migrate` runs `alembic upgrade head` once and exits; `backend` and `frontend` start after it.

- Backend health: <http://127.0.0.1:8000/api/v1/health>
- Frontend: <http://127.0.0.1:3000>

Stop the stack with `docker compose down`. `docker compose down -v` also deletes the database volume (`pgdata`).

### dbt

```sh
docker compose --profile tools run --rm dbt dbt debug
```

The `dbt` tools service runs as `dbt_transformer` on the `data` network only. `migrate` and `dbt` reuse the `heron-backend:latest` image and never pull it. Build it first (`docker compose build backend`, or `up --build`) before a standalone `docker compose run --rm migrate` or `docker compose --profile tools run --rm dbt ...`.

### Database access from the host (optional)

`db` has no host port by default. To publish it on `127.0.0.1:5432`:

```sh
cp docker-compose.override.example.yml docker-compose.override.yml
docker compose up -d
```

The override attaches `db` to an extra bridge network, `heron_db_host` (dev only). To stop using it, either run `docker compose down` while the copy still exists, or delete the copy, run `docker compose up -d --force-recreate db`, and then `docker network rm heron_db_host`. `docker compose down --remove-orphans` does not remove the network.

### Maintenance

- **Failed first init:** Postgres runs the init scripts only on an empty volume, and a partial `pgdata` skips them on restart. Fix the cause, then run `docker compose down -v` (deletes `pgdata`) and `docker compose up -d`.
- **Role password rotation** (the five role passwords): edit `.env`, then run:

  ```sh
  docker compose up -d --force-recreate db
  docker compose exec db /opt/heron/postgres/bootstrap-roles.sh
  ```

  Then recreate the services that use the changed passwords, for example `docker compose up -d --force-recreate backend`. `POSTGRES_PASSWORD` is applied only at first init; changing it later in `.env` has no effect.
- **Network option changes** (for example, a stack created before the isolated gateway mode): run `docker compose down` (without `-v`, so `pgdata` stays), then `docker compose up -d`. A plain `up` is not enough: Compose v5.5 recreates the changed networks, but reattaches the running `db` without its `db` service alias, so `migrate` fails with a name resolution error.

### Checks

Backend, from `backend/`:

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest                   # unit tests only
uv run pytest -m integration    # Docker integration suite
```

The integration suite needs Docker. It builds `heron-backend:latest`, runs in the disposable Compose project `heron-test` with fake passwords, and always removes that project with `down -v`. It never reads `.env` and never touches the `heron` project. `HERON_TEST_PROJECT` can rename the project, but only to `heron-test` or `heron-test-*`. The internet check needs outbound access; offline, it is skipped with a reason.

Frontend, from `frontend/`:

```sh
pnpm install
pnpm lint
pnpm exec tsc --noEmit
pnpm build
INTERNAL_API_URL=http://127.0.0.1:8000 pnpm dev    # optional dev server on the host
```

[CI](.github/workflows/ci.yml) runs these checks (without the integration suite) and `dbt parse` with fake connection values on every pull request and push to `main`.

## Documentation

| Document | Contents |
| --- | --- |
| [docs/heron-dwh-specification-and-plan.md](docs/heron-dwh-specification-and-plan.md) | Canonical specification, locked architectural decisions (D-numbered), and living phase tracker. |
| [docs/financial-mcp-data-warehouse-specification-plan.md](docs/financial-mcp-data-warehouse-specification-plan.md) | Initial project specification draft (reference only). |
| [AGENTS.md](AGENTS.md) | Non-negotiable architectural invariants and workflow rules for contributors and coding agents. |
| [CLAUDE.md](CLAUDE.md) | Claude Code entrypoint referencing `AGENTS.md`. |
| [LICENSE](LICENSE) | MIT License. |

Out of scope for v1: Trades & Portfolio PnL (`fct_trades`, `aggr_financial_daily_pnl`, PnL MCP tools) and OIDC / OAuth SSO login flows.
