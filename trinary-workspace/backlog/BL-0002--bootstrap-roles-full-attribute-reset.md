---
id: BL-0002
title: Make bootstrap-roles.sh reset all role attributes and fail with a clearer message
type: idea
status: open
created_at: 2026-12-13T09:16:00Z
source: T-0001 reviewer handoff (IP-0001)
promoted_to: null
---

# BL-0002: Make bootstrap-roles.sh reset all role attributes and fail with a clearer message

## Description

`docker/postgres/bootstrap-roles.sh` resets the attributes it names on every run. Drift in `CONNECTION LIMIT`, `VALID UNTIL` or role memberships survives a re-run. Its superuser guard also runs after the session `SET log_*` statements, so a run as a non-superuser fails with a less clear permission error (safely, exit 1).

## Context and evidence

- Observed by the T-0001 reviewer while testing attribute drift (IP-0001, Phase 0).
- If `pg_stat_statements` is ever enabled, confirm it does not record `ALTER ROLE ... PASSWORD` text.

## Discussion

- None yet.

## Open questions

- None
