---
id: BL-0021
title: Editable ingestion schedules in the UI
type: idea
status: open
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0021: Editable ingestion schedules in the UI

## Description

Let engineers change each source's load schedule in the UI: on or off, a cron expression in UTC with quick picks, a plain-English preview and the next three runs. Store schedules in a new `config.job_schedules` table (source name, cron, enabled, updated by, updated at), with every change audited. The Jobs page shows a Schedules strip that links to each source page; the source page opens the schedule in a right drawer.

## Context and evidence

- Wireframes: Source page drawer and Jobs Schedules strip.
- Replaces part of D30: the `INGEST_SCHEDULE_*` env vars become seed defaults; `INGEST_SCHEDULE_ENABLED` stays as a server-wide off switch. A scheduled run that finds a job running is still skipped, not queued.
- Needs a new locked decision in the spec.
- Phase 5 builds the drawer as a placeholder (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".

## Open questions

- How does the scheduler pick up a change: poll the table or get a signal from the API?
