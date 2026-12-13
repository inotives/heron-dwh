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
  <img alt="Backend: Python 3.13 + FastMCP" src="https://img.shields.io/badge/backend-Python%203.13%20%2B%20FastMCP-white?style=for-the-badge&labelColor=000000">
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

## Documentation

| Document | Contents |
| --- | --- |
| [docs/heron-dwh-specification-and-plan.md](docs/heron-dwh-specification-and-plan.md) | Canonical specification, locked architectural decisions (D-numbered), and living phase tracker. |
| [docs/financial-mcp-data-warehouse-specification-plan.md](docs/financial-mcp-data-warehouse-specification-plan.md) | Initial project specification draft (reference only). |
| [AGENTS.md](AGENTS.md) | Non-negotiable architectural invariants and workflow rules for contributors and coding agents. |
| [CLAUDE.md](CLAUDE.md) | Claude Code entrypoint referencing `AGENTS.md`. |
| [LICENSE](LICENSE) | MIT License. |

Out of scope for v1: Trades & Portfolio PnL (`fct_trades`, `aggr_financial_daily_pnl`, PnL MCP tools) and OIDC / OAuth SSO login flows.
