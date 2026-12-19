---
id: BL-0025
title: Source data checks for schema drift and deviation
type: idea
status: open
created_at: 2026-12-19T08:15:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0025: Source data checks for schema drift and deviation

## Description

After every load, check each source's raw rows against the last 30 loads and
show the result on the source page.

- Schema drift: compare the JSON keys and value types in `payload` with the
  accepted baseline. Report added keys, removed keys and changed types. An
  engineer can accept the new shape as the baseline.
- Deviation: compare rows per load, days per payload and payload size with
  the 30-load moving average. Yellow at 10% off, red at 30% off, with the
  thresholds kept as Parameters keys (BL-0020).

## Context and evidence

- Wireframes: Source page, "Data checks" section.
- Raw tables store the vendor response as `payload` JSONB, one row per asset
  per load (`backend/alembic/versions/0005_raw_tables.py`), so drift shows up
  in the payload, not in the table columns.
- Related to the model page data health map (BL-0023).
- Phase 5 builds the section as a placeholder (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "we will need to add schema-drift and deviation
  indicator here".
- [2026-12-19] Human: drift and deviation only warn; they never block the
  downstream dbt build.

## Open questions

- Where to store the baseline and check results: an `audit` table or a dbt
  model?
