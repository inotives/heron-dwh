---
id: BL-0019
title: Custom sources: user-uploaded raw rows
type: idea
status: open
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0019: Custom sources: user-uploaded raw rows

## Description

Let engineers create a named custom source (for example `asset_registry`) and upload CSV or JSON rows into it. Rows land in one fixed, append-only raw table, `raw.custom_source_rows` (`id`, `batch_id`, `table_name`, `payload` JSONB, `ingested_at`), written by an ingestion worker, never by `app_writer`. Each `table_name` can then be modelled downstream in dbt (for example `stg_custom__asset_registry`).

The UI lists sources (search by table name, last-upload date filter, newest first, 20 per page), creates a source in a right drawer, and shows a source page with an upload preview, raw rows, upload history and a link to its staging model.

## Context and evidence

- Wireframes: Custom sources and Custom source page artboards.
- Fits D17 (`ingest_writer` writes raw) and D19 (schema only through Alembic or dbt): one Alembic table instead of a table per upload.
- Column names `payload` and `ingested_at` match the existing raw tables (human, 2026-12-19).
- Phase 5 builds the pages as placeholders (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".

## Open questions

- Size limits per upload and per source?
- Which roles can create a source and upload?
- How does a dbt model pick up a new `table_name` without a code change, if at all?
