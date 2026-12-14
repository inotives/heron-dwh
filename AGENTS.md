# AGENT Guidelines

Use this file as the first routing guide when working in this repository.

heron-dwh is a containerized, multi-source financial data warehouse and MCP analytics platform. It ingests market data (`coingecko`, `yahoo_finance`) into PostgreSQL 17, transforms it through a 4-tier dbt pipeline (`raw` → `staging` → `intermediate` → `mart`), and serves unified domain data to a Next.js + D3.js web UI and to AI agents over FastMCP (`/mcp`). Ingestion and dbt jobs run in ephemeral Docker workers launched by the `backend` through `docker-socket-proxy`.

## Source of truth

- Read `docs/heron-dwh-specification-and-plan.md` before any work. It is the living specification, the locked decision log (D-numbered), and the phase tracker.
- Track phase progress only in `docs/`. Check the spec's **Phase Status Summary** for the current and next phase. This file holds stable rules and never records phase status, dates, or completion notes.
- `docs/financial-mcp-data-warehouse-specification-plan.md` is the initial reference draft only. Its Section 7 code snippets are non-binding (D1). Adapt them to the current spec; never copy them over a locked decision.
- Precedence, highest first: the user's explicit instruction in the current conversation; the spec's locked decisions; this file; the installed skills. When a lower source conflicts with a higher one, follow the higher one and say so.
- When the spec and this file disagree, fix this file in the same change.

## V1 boundaries

V1 covers Market Data & Asset Analytics (`coingecko`, `yahoo_finance`), local email/password auth with Personal Access Tokens, the 3 application roles, and Phases 0–5 of the spec (D2). Defer Trades & Portfolio PnL (`fct_trades`, `aggr_financial_daily_pnl`, PnL MCP tools) and OIDC/OAuth SSO to Phase 6 until it is explicitly started.

## Trinary workflows

This repository installs three Trinary skills in `.agents/skills/` (linked from `.claude/skills/`). Each skill's `SKILL.md` defines its roles, task cycle, records, and handoffs; read it before starting and follow it. This file does not restate those rules. Pick the skill by the size and shape of the work:

| Skill | Use it for | Records |
| :--- | :--- | :--- |
| `trinary-agents` | Large, long, or complex work: every spec phase, multi-module features, or more than about five steps. Interview, one approval of the plan (IP) and task list with a fixed verify command, dependency-tracked tasks, one independent review of the finished feature (plus per-task review for risky tasks), human acceptance. | `trinary-workspace/features/IP-XXXX--<slug>/` |
| `trinary-rapid` | Shorter, well-bounded changes: a small feature or fix with clear acceptance checks. Short interview, one plan approval with a fixed verify command, one implementation pass, one independent review for code changes, a Markdown report, human acceptance. | `trinary-workspace/rapid/RF-XXXX--<slug>/` |
| `trinary-tweak` | Small changes that need direct, repeated feedback, typically UI polish. The human asks, the agent changes, the human checks, repeat. One checkpoint commit per kept change; no plan or reviewer gate. | `trinary-workspace/tweak/TW-XXXX--<slug>/` |

- If the work outgrows its skill, escalate: a tweak that needs upfront decisions moves to `trinary-rapid`; a rapid feature that needs multiple tasks moves to `trinary-agents`. Follow each skill's own escalation rules.
- All three skills share `trinary-workspace/backlog/` (`BL-XXXX--<slug>.md`) for ideas, bugs, and follow-ups.
- `trinary-workspace/` stays local and ignored because this is a public repository. Only `trinary-workspace/backlog/` is committed so backlog items can be shared. Never force-add other workspace files, even when a skill allows it.
- Because workspace records are local, an agent on another machine or in a cloud session cannot see in-progress plans, tasks, or handoffs. Do not assume they exist; ask the user. Durable decisions and phase outcomes belong in `docs/`.
- Backlog items sync one-way to GitHub Issues (`.github/workflows/backlog-issues.yml`). A pull request that touches `backlog/` validates the items and previews the issue changes in the job summary; a push to `main` applies them. Each item maps to one issue titled `[BL-XXXX] <title>` with labels `backlog`, `type:<type>`, `status:<status>`. `open` and `discussing` keep the issue open; `promoted` closes it as completed; `dropped` closes it as not planned. The file is the source of truth: the sync overwrites issue title, body, and managed labels, so edit the file, not the issue. Keep frontmatter `id`, `title`, `type`, and `status` valid, or the check fails.
- Before changing code for active Trinary work, read its records in `trinary-workspace/` as the skill directs.
- Every Trinary change still obeys the Architecture guardrails and Working rules below.

## Project phase workflow

1. Work on one phase at a time, in the order of the spec's phase tracker, unless the user directs otherwise.
2. Deliver every spec phase with `trinary-agents`; one phase is one IP. Follow the skill's cycle from feature branch to human acceptance. Record any new locked decision in the spec's decision table.
3. After all tasks are done, verify every phase Exit Criterion with live commands and tests after the final edit. Do not mark a phase complete on partial evidence.
4. Ask the human for final acceptance and record it separately. A phase is not complete without it.
5. Only after acceptance, update the **Phase Status Summary** table and the phase's completion note in `docs/heron-dwh-specification-and-plan.md`. This is the only place phase status is recorded; do not add status to `README.md` or this file.
6. Do not push, merge, or publish without the user's explicit request.

## Architecture guardrails

The spec is the authority for architecture: exact grants, networks, service layout, auth details, and data models live there and are refined phase by phase. This section lists only the stable rules that are easy to break silently in code. Each D-number points to the rationale in the spec.

1. Every Postgres role keeps its own boundary (D17, D19). Never widen a grant to make code or a test work. The runtime `backend` never uses `migrator` credentials.
2. `mcp_reader` is read-only and limited to `mart.*`. All domain reads, REST and MCP, go through it (D8).
3. Never mount `/var/run/docker.sock`. Build workers only from the fixed launch template; callers never pass raw Docker arguments (D7, D11).
4. A worker gets only its job type's credentials, and no worker can reach `docker-proxy` (D17, D18).
5. The browser never holds a token. Next.js keeps it in an `httpOnly` cookie and calls the backend server-side (D20).
6. `raw` is append-only, `staging` never joins across sources, and schema changes go only through Alembic or dbt (D19).
7. Require `Authorization: Bearer` on REST and `/mcp`, enforced with the three application roles `super_admin`, `data_engineer`, `data_analyst` (D9, D12).

## Security guardrails

This is a public repository. Treat every log line, `audit.*` row, API response, UI view, issue, commit, and CI log as readable by strangers. These rules apply to code, tests, docs, and to agents themselves.

### Secrets inventory

Secrets include: Postgres role passwords and connection URLs, the JWT signing secret, login JWTs, Personal Access Tokens and their hashes, password hashes, seed user passwords, vendor API keys (for example a CoinGecko key), and `GITHUB_TOKEN` or any other CI secret. When in doubt, treat a value as a secret.

### Storage and configuration (D15)

- Secrets come only from the git-ignored `.env` or the CI secret store. Never hard-code them in code, SQL, Compose files, Dockerfiles, dbt profiles, tests, or docs. `profiles.yml` reads credentials with `env_var()`.
- Add every new variable to `.env.example` with an obvious placeholder (`change-me`), never a real or realistic value. The backend refuses to start if a required secret is missing, empty, or still a placeholder (D15).
- Never commit `.env`, `.env.*` (except `.env.example`), keys, certificates, dumps, or `pgdata/`.
- Hold secrets in `pydantic.SecretStr` (or an equivalent masked type) in settings, so `repr()`, `str()`, and validation errors never print them.
- Never put a secret in a `NEXT_PUBLIC_*` variable; Next.js ships those to the browser.

### Logs and audit records

- Never log a secret, at any level, including `DEBUG`. Never log full settings objects, environment dumps, request headers, or request bodies of auth endpoints.
- Mask the `Authorization` header and any `token`, `password`, `secret`, `api_key`, or `key` field before logging. Log a PAT only by its non-secret prefix.
- Render database URLs only with the password masked (for example SQLAlchemy `URL.render_as_string(hide_password=True)`). Never log a raw DSN.
- Do not enable HTTP client or driver debug logging (`httpx`, `asyncpg`, `docker`) that prints headers or query strings. Send vendor API keys in headers, not URLs, where the vendor allows it.
- Worker output is persisted to `audit.job_logs` and shown in the UI. Workers must never print credentials. The orchestrator redacts every known secret value before it writes a log line, as defense in depth.
- Exception messages and tracebacks can carry secrets. Do not return tracebacks in API responses; return a generic error with a correlation ID and log the detail after redaction.

### Workers and containers

- Pass a worker only the credentials its job type needs: ingestion workers get `ingest_writer` and the relevant vendor key; dbt workers get `dbt_transformer` (D17). Never forward the backend's whole environment.
- Never expose container `Env`, `docker inspect` output, or the launch template's environment through the API, UI, or `audit.*` rows.
- Do not run `dbt` with `--debug` or `--log-level debug` in workers, and never persist `profiles.yml` contents.

### API and UI

- Response models never include `password_hash`, `token_hash`, signing secrets, or connection strings. Use explicit Pydantic response models; never return ORM rows or settings directly.
- Show a new PAT exactly once at creation. Never return it again.
- Error messages for auth failures stay generic (`invalid credentials`); never reveal whether an email exists.

### Repository, CI, and backlog

- Backlog items and GitHub Issues are public. Never put secrets, internal hostnames, personal data, or unredacted logs in them.
- In GitHub Actions, never `echo` or print a secret, and grant each job the least `permissions` it needs. Never use `pull_request_target` or `workflow_run` together with a checkout or execution of pull request code; those triggers run with write tokens and secrets.
- The `Secret scan` workflow (`.github/workflows/secret-scan.yml`, gitleaks) runs on every pull request and push to `main`. Never disable it or add an allowlist entry without the user's approval.
- Use obviously fake values in tests and fixtures (`test-secret-not-real`). Never copy a real key into a test, even temporarily.

### Agent behavior

- Do not print, `cat`, or paste `.env`, `env`, `printenv`, `docker compose config`, `docker inspect`, or `pg_dumpall --roles-only` output into chat, handoffs, commit messages, PR descriptions, or issues. Check that a variable is set with a test such as `[ -n "$VAR" ]` instead of echoing it.
- Never add a secret to `trinary-workspace/` records or to memory.
- Before committing, review the staged diff for secrets, and run gitleaks locally when Docker is available (see Verification). Stop and tell the user if a secret appears.

### If a secret leaks

Treat any secret that reached git history, a log, an issue, or a CI log as compromised. Stop, tell the user, and rotate it. Deleting the commit or line is not enough.

## Working rules

- Keep edits scoped to the assigned task. Inside a phase, stay within that phase's scope. Work outside a phase (through `trinary-rapid` or `trinary-tweak`) is allowed only when the user asks for it. Do not overwrite another agent's work unless the task explicitly requires it.
- Preserve existing documentation and comments unrelated to the change.
- Never commit generated artifacts (`target/`, `dbt_packages/`, `.next/`, `node_modules/`).
- Follow the Security guardrails above for every change.
- Change database schema only through Alembic migrations (`auth`, `config`, `audit`, `raw`) or dbt models (`staging`, `intermediate`, `mart`). Change roles and role attributes only through `init-roles.sql` plus `bootstrap-roles.sh` (D19). Never alter tables, roles, or grants by hand.
- Never weaken a database role's grants or an application role's permissions to make a test pass.
- Changes reach `main` only through a pull request that passes the required checks and is squash-merged. Work on a branch, never commit to or push `main` directly, and never force-push or delete it. The repository rulesets let the admin bypass the pull request rule, and agents act with the user's credentials; use that bypass only when the user explicitly asks for it in the current conversation. Do not change or disable the rulesets without the user's approval.

## Coding guidelines

### Think before coding

- State assumptions. Surface meaningful alternatives and tradeoffs rather than silently choosing one.
- Ask when a missing decision materially changes scope, security, data correctness, or architecture.
- Define success criteria and a brief verification plan for multi-step work.

### Simplicity first

- Build the minimum that solves the requested problem.
- Do not add speculative flexibility, single-use abstractions, or unrelated error handling.
- Prefer existing project patterns and the standard library before new dependencies.

### Surgical changes

- Touch only files and lines needed for the task.
- Do not refactor or clean up unrelated code.
- Remove only imports, variables, or functions made unused by the current change.

### Goal-driven execution

For non-trivial work, state concise verifiable steps:

```text
1. <step> → verify: <check>
2. <step> → verify: <check>
```

Add or update the smallest focused test for non-trivial behavior. Tests run against a disposable database built from `init-roles.sql`, `bootstrap-roles.sh`, and the Alembic migrations, so role and grant tests exercise the real privileges. Never test against a developer's persistent `pgdata` volume.

### Verification

After the final edit, run the relevant checks and report the exact observed results:

- Backend: `ruff check`, `ruff format --check`, `pytest`.
- dbt: `dbt build` (or `dbt compile` when no database is available) using `dbt_transformer`.
- Frontend: `eslint`, `tsc --noEmit`, and the OpenAPI type drift check.
- Stack: `docker compose up` health and the phase's Exit Criteria.
- CI scripts: `python3 -m unittest discover -s .github/scripts -p 'test_*.py'` when `.github/scripts/` changes.
- Secrets: `docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.28.0 git /repo --redact --no-banner` before committing.

If a check cannot run, say so and why. Do not report a skipped check as passing.

## Technical English

Use short, direct sentences in planning documents, tasks, handoffs, the spec, and agent instructions. Use one term for one concept. Prefer active voice and common words. Keep paths, identifiers, and command names exact. State conditions, actions, and expected results clearly.
