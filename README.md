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
- `curl` and [jq](https://jqlang.org/) for the API examples below.

### Run the stack

```sh
cp .env.example .env    # then replace every change-me value
docker compose up -d --build
```

`migrate` runs `alembic upgrade head` once and exits; `backend` and `frontend` start after it.

- Backend health: <http://127.0.0.1:8000/api/v1/health>
- Frontend: <http://127.0.0.1:3000>

Stop the stack with `docker compose down`. `docker compose down -v` also deletes the database volume (`pgdata`).

### Accounts and access

`.env` needs these variables (see `.env.example`):

- `JWT_SECRET_KEY`: the login JWT signing key, at least 32 characters. Generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it ends every login session; PATs keep working.
- `JWT_TTL_MINUTES`: the login session length in minutes (default 60, range 1–1440). There is no refresh: when the JWT expires, log in again. The browser session cookie expires at the same time.
- `SEED_SUPERADMIN_EMAIL` and `SEED_SUPERADMIN_PASSWORD`: required.
- `SEED_DATA_ENGINEER_*` and `SEED_DATA_ANALYST_*`: optional. In `.env.example` they ship as `change-me`, which the backend refuses. Set real passwords, or leave both values of a pair empty to skip that account.

A `.env` created before these variables existed fails: Compose stops at config time with `JWT_SECRET_KEY is required` (or the seed variable), and the backend refuses to start until every value is valid. Its error names only the variable, never the value.

Rules for seed accounts and every other account:

- Passwords need 12 to 128 characters. There are no composition rules.
- Emails are trimmed and lowercased, and must be ASCII without spaces. The three seed emails must differ; the backend refuses a repeated one.
- Emails cannot be changed after the account is created.

**Seeding.** The backend creates the configured seed accounts at startup. To run the same seed by hand:

```sh
docker compose exec backend python -m src.cli seed
```

The seed never changes an existing account. It skips any email that already exists, so editing a seed password in `.env` later does not reset that password. The output shows only counts, roles and emails.

**Log in.** The web UI is at <http://127.0.0.1:3000/login>. For the API, get a login JWT. The password goes through a pipe, never onto a command line (`printf` is a shell builtin):

```sh
read -rs HERON_PASSWORD    # type the password; it is not shown
JWT=$(printf '%s' "$HERON_PASSWORD" \
  | jq -Rs --arg email admin@example.com '{email: $email, password: .}' \
  | curl -sf http://127.0.0.1:8000/api/v1/auth/login \
      -H 'Content-Type: application/json' --data-binary @- \
  | jq -r .access_token)
unset HERON_PASSWORD
curl -s http://127.0.0.1:8000/api/v1/auth/me -H "Authorization: Bearer $JWT"
```

`-H "Authorization: Bearer $JWT"` puts the token on curl's command line, where other local users can see it in the process list. On a shared host, write the header to a file readable only by you and pass `-H @file` instead.

Every login failure returns the same `401 invalid credentials`. After 10 failed attempts for one email within 15 minutes, the login returns `429` until the oldest failure is 15 minutes old. A wrong current password on a password change counts too. The limiter is in memory: `docker compose restart backend` clears it. Existing sessions and PATs keep working during a lock.

**Personal Access Tokens.** API scripts and MCP clients use a PAT instead of the short-lived login JWT. These writes need a login JWT; a PAT gets `403 login session required`:

- creating or revoking your own PAT, and changing your password;
- the `super_admin` writes: creating a user, changing a user (`PATCH`), and revoking a user's PAT.

Every read, including the `super_admin` reads of users and their PATs, accepts a PAT.

```sh
PAT=$(curl -sf http://127.0.0.1:8000/api/v1/auth/tokens \
    -H "Authorization: Bearer $JWT" -H 'Content-Type: application/json' \
    -d '{"name": "laptop", "expires_in_days": 30}' \
  | jq -r .token)
curl -s http://127.0.0.1:8000/api/v1/auth/tokens -H "Authorization: Bearer $PAT"
```

The token (`heron_pat_...`) is shown only in the create response; store it then. `expires_in_days` is 1–365 (default 90); every PAT expires. Revoke one with `curl -X DELETE http://127.0.0.1:8000/api/v1/auth/tokens/<id> -H "Authorization: Bearer $JWT"`.

A password change (`POST /api/v1/auth/password`) ends every login session of that user, including the current one, and returns a new JWT. Existing PATs stay valid. A `super_admin` can reset a password or deactivate a user with `PATCH /api/v1/admin/users/<id>`; both end the user's login sessions, and deactivation also blocks every PAT. The last active `super_admin` cannot be demoted or deactivated (`409`).

**MCP clients.** The MCP endpoint is `http://127.0.0.1:8000/mcp` (streamable HTTP). Configure the client with the header `Authorization: Bearer <PAT>`. A request without a valid token gets `401`. Every role, `data_analyst` included, can use the tools:

| Tool | Returns |
| --- | --- |
| `whoami` | The caller's id, email and role. |
| `list_tracked_assets` | Tracked assets with class, currency, status, Yahoo ticker and CoinGecko id. |
| `get_price_history` | Daily prices of one active asset (default: last 90 days; at most 1,830 days). |
| `get_market_summary` | Latest price, returns (1d, 7d, 30d, 90d, YTD), 30-day volatility, 52-week range and days since the last price. |
| `compare_assets` | Returns, volatility, drawdown, correlations and a rebased series for 2 to 10 assets. |

The tools read only `mart.*` as the read-only `mcp_reader` role, so they cannot change anything. Step-by-step setup for MCP Inspector, Claude Desktop and Claude Code is in [docs/mcp-clients.md](docs/mcp-clients.md). To check the endpoint with curl:

```sh
curl -s http://127.0.0.1:8000/mcp \
  -H "Authorization: Bearer $PAT" \
  -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "curl", "version": "0"}}}'
```

The response is an `initialize` result; the `mcp-session-id` response header names the session. A session belongs to the user who opened it.

### Market data

Every role reads the warehouse over REST with a login JWT or a PAT. These routes use the read-only `mcp_reader` role, like the MCP tools:

```sh
curl -s "http://127.0.0.1:8000/api/v1/market/assets?asset_class=crypto" -H "Authorization: Bearer $PAT"
curl -s http://127.0.0.1:8000/api/v1/market/assets/BTC -H "Authorization: Bearer $PAT"
curl -s "http://127.0.0.1:8000/api/v1/market/prices/BTC?start_date=2026-01-01" -H "Authorization: Bearer $PAT"
curl -s "http://127.0.0.1:8000/api/v1/market/summary?symbols=BTC&symbols=AAPL" -H "Authorization: Bearer $PAT"
```

Prices are daily, for completed UTC days only. When several sources have a price for the same day, the source whose mapping has the lowest `priority` wins, and a lower-priority source fills the days the preferred one is missing. Only `yahoo_finance` provides prices today. Returns and risk figures use `adjusted_close`: Yahoo's close adjusted for splits and dividends; Yahoo's `close` (adjusted for splits only) is returned as well. Yahoo restates its history after each split or dividend, but a regular run re-fetches only the last 30 days, so older days keep the earlier basis. After a split or dividend of a tracked asset, reload its history with `{"days": 365}` in the trigger body, or the 90-day and YTD figures will be off. A 365-day reload re-bases only the last year: a price history or comparison window longer than that still mixes bases ([BL-0018](trinary-workspace/backlog/BL-0018--yahoo-adjustment-basis-across-batches.md)). An unknown symbol, or an inactive one on prices and summary, gets `404`; a bad symbol or date range gets `422`. The asset registry for engineers stays at `/api/v1/assets`.

### Ingestion jobs

Ingestion runs in short-lived worker containers. The backend starts them through `docker-proxy` from one fixed, hardened template, and they write vendor data to `raw.*` as `ingest_writer`. A `yahoo_finance` run fetches daily OHLCV for every active Yahoo mapping over a trailing window. A `coingecko` run fetches two catalogues, the coin list (with platforms) and the asset platforms, and needs no mapping. Runs are all-or-nothing: if one request fails, the run writes no rows.

Variables (see `.env.example`):

- `INGEST_WRITER_PASSWORD`: required. The backend only passes it to workers.
- `COINGECKO_API_KEY`: optional CoinGecko Demo key. Leave it empty to run keyless; requests are then paced more slowly.
- `INGEST_LOOKBACK_DAYS` (default 30), `JOB_TIMEOUT_SECONDS` (default 900), `JOB_LOG_RETENTION_DAYS` (default 30).
- `INGEST_SCHEDULE_ENABLED` (default `false`), `INGEST_SCHEDULE_COINGECKO` and `INGEST_SCHEDULE_YAHOO_FINANCE`: daily UTC crons. **The ingestion crons are off by default**, so a dev stack never calls the vendors unless you turn them on. The scheduler still runs the daily job-log prune.
- `WORKER_IMAGE_NAME` (default `heron-backend:latest`) and `DEV_WORKSPACE_PATH` (dev only: the absolute path to `backend/`, mounted read-only into workers so code edits apply without a rebuild).

Assets and vendor mappings live in `config.*`, seeded with `BTC`, `ETH`, `AAPL` and `SPY`. To load your own list, see [Import tracked assets](#import-tracked-assets). `data_engineer` and `super_admin` manage them with `GET`/`POST /api/v1/assets`, `PATCH /api/v1/assets/<id>`, `POST /api/v1/assets/<id>/mappings` and `PATCH /api/v1/mappings/<id>`. There is no delete: set `is_active` to `false`.

Trigger a run and read its logs as a `data_engineer` or `super_admin` (a login JWT or a PAT):

```sh
JOB=$(curl -sf -X POST http://127.0.0.1:8000/api/v1/sources/coingecko/trigger \
    -H "Authorization: Bearer $PAT" -H 'Content-Type: application/json' \
    -d '{"days": 7}' | jq -r .id)
curl -s http://127.0.0.1:8000/api/v1/jobs/$JOB -H "Authorization: Bearer $PAT"
curl -s "http://127.0.0.1:8000/api/v1/jobs/$JOB/logs?after_seq=0" -H "Authorization: Bearer $PAT"
curl -s "http://127.0.0.1:8000/api/v1/jobs?source=coingecko&limit=10" -H "Authorization: Bearer $PAT"
```

The body is optional (`days` 1–365; the default is `INGEST_LOOKBACK_DAYS`). A job goes `PENDING` → `RUNNING` → `SUCCESS` or `FAILED`; a failed job has a `failure_reason` (`worker_failed`, `invalid_result`, `timeout`, `launch_failed` or `orchestrator_restarted_or_container_lost`), and `result` holds per-asset (Yahoo) or per-catalogue (CoinGecko) counts and error codes. Log lines are redacted before they are stored. Page through them with `next_after_seq`.

A trigger gets `409` when the source already has an active job, or for `yahoo_finance` when it has no active mapping, and `503` while Docker is unavailable. `GET /api/v1/health/details` shows a `docker` entry. After a backend restart, running workers are picked up again and finished ones get their real outcome. Worker containers are removed when their job ends: `docker ps -a --filter label=heron.managed=true` should be empty when no job runs.

Yahoo Finance is best-effort (D13): it uses `yfinance`, which has no official API and can break or be throttled.

### Import tracked assets

Until the UI import exists, load the tracked assets and their Yahoo tickers from two CSV files in one host folder. Set `TRACKED_ASSETS_DIR` in `.env` to that folder's absolute path, then run:

```sh
docker compose --profile tools run --rm import-assets
```

- `tracked-assets.csv` (required): `id,symbol,name,category`. Each row adds or updates the asset with that symbol. `category` is `crypto`, `stock` (stored as `equity`) or `commodity`; the CSV `id` is kept in `metadata.csv_id`.
- `yahoo-finance-params.csv` (optional): `symbol,ticker,is_active`. Each row sets the asset's `yahoo_finance` ticker. An asset without a row is not fetched from Yahoo.

The import checks both files first and writes nothing if any row is invalid; it prints the line number and the reason. It never deactivates or deletes rows that are missing from the files. To fix a ticker Yahoo rejects, change it or set `is_active` to `false`, then import again: one bad ticker fails the whole Yahoo run. The service mounts the folder read-only and connects as `app_writer`.

### dbt

Every successful ingestion run queues a full `dbt build` in a short-lived dbt worker container. The worker runs as `dbt_transformer` on the `data` network only and fills `staging`, `intermediate` and `mart`. One build runs at a time; requests that arrive while a build is queued join it, so several loads cause one refresh. Queue a build by hand as a `data_engineer` or `super_admin`:

```sh
curl -s -X POST http://127.0.0.1:8000/api/v1/dbt/trigger -H "Authorization: Bearer $PAT"
curl -s "http://127.0.0.1:8000/api/v1/jobs?job_type=dbt&limit=5" -H "Authorization: Bearer $PAT"
```

The trigger answers `202` with the queued dbt job, or `503` while Docker is unavailable. A dbt job's `result.build` holds the counts per status and the ids of failed nodes; any model error or failing test ends it `FAILED`. After a successful build the worker also runs `dbt source freshness`: `result.freshness` holds the counts per status and the ids of raw sources not loaded in the last 36 hours. Freshness only warns; it never fails the job. The backend needs `DBT_TRANSFORMER_PASSWORD` in `.env` only to hand it to dbt workers.

The marts readable by `mcp_reader` are `mart.dim_assets`, `mart.dim_coingecko_coins`, `mart.dim_coingecko_asset_platforms`, `mart.dim_dates`, `mart.dim_sources`, `mart.fct_daily_ohlcv` (Yahoo, one row per asset and completed UTC day), `mart.fct_daily_prices` (one price per asset and completed UTC day, picked by source priority), `mart.obt_agent_market_summary` (one row per active asset) and the snapshot `mart.snp_asset_metadata` (history of the asset registry).

Run dbt by hand with the tools service:

```sh
docker compose --profile tools run --rm dbt dbt debug
docker compose --profile tools run --rm dbt dbt build
```

To run dbt from `backend/` on the host instead, publish the database port (see below) and set `DB_HOST=127.0.0.1`, `DB_PORT=5432`, `DB_NAME` and `DBT_ENV_SECRET_TRANSFORMER_PASSWORD` (the value of `DBT_TRANSFORMER_PASSWORD`) in your shell. `profiles.yml` reads the `DBT_ENV_SECRET_` name so dbt scrubs the password from its logs.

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
- **Trinary skill updates:** follow [Update the Trinary skills](INSTRUCTIONS.md#update-the-trinary-skills) in `INSTRUCTIONS.md`.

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
| [docs/mcp-clients.md](docs/mcp-clients.md) | Connect MCP Inspector, Claude Desktop or Claude Code to the local `/mcp` endpoint. |
| [docs/financial-mcp-data-warehouse-specification-plan.md](docs/financial-mcp-data-warehouse-specification-plan.md) | Initial project specification draft (reference only). |
| [AGENTS.md](AGENTS.md) | Non-negotiable architectural invariants and workflow rules for contributors and coding agents. |
| [INSTRUCTIONS.md](INSTRUCTIONS.md) | Maintenance procedures, such as updating the Trinary skills. |
| [CLAUDE.md](CLAUDE.md) | Claude Code entrypoint referencing `AGENTS.md`. |
| [LICENSE](LICENSE) | MIT License. |

Out of scope for v1: Trades & Portfolio PnL (`fct_trades`, `aggr_financial_daily_pnl`, PnL MCP tools) and OIDC / OAuth SSO login flows.
