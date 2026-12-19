---
id: BL-0023
title: Per-build row metrics and the data health map
type: idea
status: open
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0023: Per-build row metrics and the data health map

## Description

Record row counts per dbt build and per model, and per-day row counts for marts, so the model page can show: rows and change versus the previous build, assets updated, average rows over the last 30 builds, and the data health map.

The data health map shows the last 30 days, one box per day. Each day is compared with the average of the 30 days before it (a moving window): cyan within 10%, yellow 10 to 30% off, red over 30% off. This flags a sudden drop or spike in a day's row count. Hover shows the date, rows, the deviation and the window average.

## Context and evidence

- Wireframes: Model page tiles.
- The worker code records no row counts today.
- Window and thresholds come from Parameters keys (BL-0020).
- Phase 5 builds the tiles as placeholders (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".

## Open questions

- Equities have no weekend rows; does the moving window flag every weekend? Consider comparing weekdays and weekends separately if it is noisy.
- Where to store per-day counts: a dbt model or an audit table?
