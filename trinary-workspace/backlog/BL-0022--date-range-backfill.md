---
id: BL-0022
title: Date-range backfill for sources and models
type: idea
status: open
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0022: Date-range backfill for sources and models

## Description

Let a manual load take a start and end date instead of only a trailing number of days (D29). Both the source page Load box and the model page Backfill box get a "Last N days / Date range" switch. A range spans at most 365 days.

## Context and evidence

- Wireframes: Source page Load box and Model page Backfill box.
- D29 accepts only `days` (1 to 365) today; the trigger API and the workers need `start_date` and `end_date`.
- Phase 5 builds the switch as a placeholder (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".

## Open questions

- Do Coingecko and Yahoo both support arbitrary historical ranges at the needed granularity?
