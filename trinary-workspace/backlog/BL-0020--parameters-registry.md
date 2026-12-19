---
id: BL-0020
title: Parameters: key-value settings registry
type: idea
status: open
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: null
---

# BL-0020: Parameters: key-value settings registry

## Description

A key-value registry for non-secret settings that engineers and super admins edit in the UI. Values can be text, number, boolean, array or JSON, validated by type. Changes are audited. Export and import as JSON.

## Context and evidence

- Wireframes: Parameters artboard.
- Holds health-map settings (`quality.health_map.window_days`, `warn_pct`, `alert_pct`, see BL-0023) and UI settings such as `ui.chart_colors`.
- Never stores secrets; secrets stay in `.env` (D15).
- Phase 5 builds the page as a placeholder (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".

## Open questions

- Which existing env settings move here, if any?
- Does the backend cache values or read them per request?
