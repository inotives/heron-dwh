---
id: BL-0003
title: Revisit how dbt assigns models to staging, intermediate and mart
type: idea
status: promoted
created_at: 2026-12-13T09:30:00Z
source: T-0003 worker handoff (IP-0001)
promoted_to: IP-0004
---

# BL-0003: Revisit how dbt assigns models to staging, intermediate and mart

## Description

dbt builds a model's fully qualified name without its model-path root, so `backend/dbt_project.yml` assigns schemas by folder name: vendor folders (`coingecko`, `yahoo_finance`) go to `staging`, domain folders (`assets`, `market_prices`) go to `mart`, and everything else falls back to `intermediate`. Every new vendor or domain folder must be added to that list, and those names must not be reused under `src/shared_dbt/intermediate`.

## Context and evidence

- Found while building the dbt configuration in T-0003 (IP-0001, Phase 0). The fallback is safe, because `mcp_reader` cannot read `intermediate`.
- An alternative is to set `+schema` per model in properties YAML, or to add a CI check that every model under `src/sources` resolves to `staging` and every model under `src/domains` resolves to `mart`.
- The T-0003 reviewer found that a snapshot using the legacy `config(target_schema=...)` bypasses `generate_schema_name`. It fails closed at run time (permission denied), but should be forbidden by convention or a CI check.
- Also consider renaming the dbt password variable with dbt's `DBT_ENV_SECRET_` prefix, which dbt scrubs from its logs. This would need a check against D15 naming.

## Discussion

- 2026-12-15: Promoted into IP-0004 (Phase 3). The human chose all three
  parts: keep the folder-to-schema mapping, add a test that parses the dbt
  manifest and checks every node's schema and forbids legacy `target_schema`,
  and read the dbt password as `DBT_ENV_SECRET_TRANSFORMER_PASSWORD` so dbt
  scrubs it from its logs.

## Open questions

- Settle this before Phase 3 adds the first models.
