---
id: BL-0013
title: Register new ingestion jobs under the reconciliation lock
type: bug
status: open
created_at: 2026-12-15T19:20:00Z
source: IP-0004 T-0009 independent review, round 1 (Pre-existing)
promoted_to: null
---

# BL-0013: Register new ingestion jobs under the reconciliation lock

## Description

`Orchestrator.submit()` creates the `PENDING` ingestion job and only then adds it to `_launching`, outside the reconciliation lock. A reconciliation pass that takes its `active()` snapshot after the insert commits, and reaches the job before `submit()` resumes, fails the fresh job as `orchestrator_restarted_or_container_lost` while its worker still launches. Since IP-0004, that ingestion's later `SUCCESS` also matches no row, so it never queues a dbt build.

## Context and evidence

- Found by the IP-0004 T-0009 review (`backend/src/core/orchestrator.py`, `submit()`).
- Rare: reconciliation passes run at startup, on a leader change, or after errors.
- The dbt claim (`check_dbt_queue`) already uses the fix: claim and register as launching under `_reconcile_lock`.
- A test should fail before the fix: run a reconciliation pass between job creation and registration.

## Discussion

- None yet.

## Open questions

- None.
