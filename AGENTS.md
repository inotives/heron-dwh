# AGENTS.md — Heron DWH Engineering & Agent Guide

This file defines the canonical context, architectural invariants, and workflow rules for coding agents working in `heron-dwh`.

## 1. Source of Truth

1. Always read [docs/heron-dwh-specification-and-plan.md](docs/heron-dwh-specification-and-plan.md) before starting work. It is the living specification, decision log, and phase tracker.
2. [docs/financial-mcp-data-warehouse-specification-plan.md](docs/financial-mcp-data-warehouse-specification-plan.md) is preserved only as the initial reference draft; its Section 7 code snippets are **non-binding** and must be adapted to live context.

## 2. Phase Execution Protocol

1. **Stay in phase scope:** Work on one phase at a time as ordered in `docs/heron-dwh-specification-and-plan.md` unless explicitly directed otherwise.
2. **Verify exit criteria:** Do not mark a phase complete until every exit criterion has been verified against live commands/tests after your final edit.
3. **Update the living plan:** At the end of a phase, update the **Phase Status Summary** table and phase notes in `docs/heron-dwh-specification-and-plan.md`.

## 3. Non-Negotiable Architectural Invariants

* **Root Layout:** Keep the monorepo rooted directly at `heron-dwh/` (`backend/`, `frontend/`, `docker/`, `docker-compose.yml`). Do not nest another project root directory.
* **Database Role Isolation:**
  * `mcp_reader`: Strictly `SELECT` on `mart.*` only, with `default_transaction_read_only = on` and `statement_timeout`. Must back **FastMCP (`/mcp`)** and all unified domain read endpoints.
  * `app_writer`: Read/write on `auth`, `config`, `audit`, `raw`. Must back auth, user management, job orchestration, and the asset/mapping registry.
  * `dbt_transformer`: `SELECT` on `raw` and `config`; read/write on `staging`, `intermediate`, and `mart`.
  * `init-roles.sql` and migrations must use `ALTER DEFAULT PRIVILEGES FOR ROLE ...` so Alembic-created and dbt-created tables inherit grants properly.
* **Application Auth & RBAC:**
  * Enforce `Authorization: Bearer <token>` across REST API, Frontend, and `/mcp`.
  * Keep `auth.users` separated from `auth.auth_accounts` (`provider`, `provider_subject`, nullable `password_hash`) so OIDC/OAuth providers can be added later without migrating user IDs.
  * Enforce the 3 roles consistently: `super_admin`, `data_engineer`, `data_analyst`.
* **Warehouse & dbt Discipline:**
  * Follow `raw` $\rightarrow$ `staging` (1:1, zero cross-source joins) $\rightarrow$ `intermediate` (cross-source joins & entity resolution via `config.asset_source_mappings`) $\rightarrow$ `mart`.
  * Always include a custom `generate_schema_name` macro so dbt writes to exact target schemas (`staging`, `intermediate`, `mart`) rather than `<target_schema>_<custom_schema>`.
* **Ephemeral Worker & Coordinator Rules:**
  * Run `backend` pinned to `uvicorn --workers 1` with a startup coordinator advisory lock so `APScheduler` and the DAG queue never duplicate.
  * Connect `docker-py` to `docker-socket-proxy` via `DOCKER_HOST` (never mount `/var/run/docker.sock` directly into `backend`).
  * Launch workers with `auto_remove=False`, attach `heron.managed=true` and `heron.job_run_id` labels, stream stdout/stderr to `audit`, capture dbt `run_results.json` metadata, and remove containers explicitly in `finally:`.
  * Reconcile orphaned `RUNNING` jobs on `backend` startup, and use a coalescing DAG queue + session-held `pg_advisory_lock` so concurrent ingestion completions do not drop dbt refreshes.
* **Frontend & Type Safety:**
  * Generate TypeScript API types directly from FastAPI's OpenAPI schema via `openapi-typescript`.
  * Separate `INTERNAL_API_URL` (server-side inside Docker, e.g. `http://backend:8000`) from `NEXT_PUBLIC_API_URL` (browser requests).

## 4. Coding & Verification Standards

* Keep changes focused, modular, and free of duplicated logic.
* Preserve existing documentation and comments unrelated to your changes.
* Never commit secrets, `.env` files, or generated build artifacts (`target/`, `dbt_packages/`, `.next/`, `node_modules/`).
* Run the relevant test suite, linters (`ruff`, `eslint`/`tsc`), or `dbt` checks after your final edit and report exact observed results.
