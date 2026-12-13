---
id: BL-0001
title: Restrict database CONNECT and TEMP to the application roles
type: idea
status: open
created_at: 2026-12-13T09:12:05Z
source: T-0001 worker handoff (IP-0001)
promoted_to: null
---

# BL-0001: Restrict database CONNECT and TEMP to the application roles

## Description

PostgreSQL grants `CONNECT` and `TEMP` on every database to `PUBLIC` by default. Revoking both from `PUBLIC`, then granting `CONNECT` to each of the five application roles (and `TEMP` only where needed), would further narrow what any role can do.

## Context and evidence

- Proposed as optional hardening in the T-0001 worker handoff (IP-0001, Phase 0). The Phase 0 role matrix is already enforced at the schema and table level.

## Discussion

- None yet.

## Open questions

- Which roles need `TEMP` (dbt may use temporary tables for some materializations)?
