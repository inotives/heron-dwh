---
id: BL-0024
title: Allow Personal Access Tokens that never expire
type: idea
status: promoted
created_at: 2026-12-19T08:05:00Z
source: Phase 5 wireframe review (human chose backlog + placeholder)
promoted_to: IP-0006
---

# BL-0024: Allow Personal Access Tokens that never expire

## Description

Add a "Never expire" option to token creation. Such a token works until it is revoked. The UI recommends an expiry for scripts and agents.

## Context and evidence

- Wireframes: Account settings, Access tokens tab.
- Conflicts with locked decision D22 (every PAT expires; `expires_in_days` 1 to 365). The human chose to allow it on 2026-12-19; the spec decision must change before this is built.
- Phase 5 shows the option as a placeholder (human, 2026-12-19).

## Discussion

- [2026-12-19] Human: "into backlogs. but build the placeholder first".
- [2026-12-19] Human chose to include this item in Phase 5a (IP-0006).

## Open questions

- Should super admins be able to forbid never-expiring tokens?
- Should the token list warn about tokens unused for a long time?
