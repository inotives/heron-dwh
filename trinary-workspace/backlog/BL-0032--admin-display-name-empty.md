---
id: BL-0032
title: Store an admin-set empty display name as NULL
type: bug
status: open
created_at: 2026-12-19T16:55:00Z
source: IP-0006 feature review (pre-existing finding)
promoted_to: null
---

# BL-0032: Store an admin-set empty display name as NULL

## Description

`PATCH /api/v1/admin/users/{id}` stores `display_name: ""` as an empty
string, while `PATCH /api/v1/auth/me` (Phase 5a) stores NULL. Normalize the
admin path to NULL too, so both mean "show the email". The 5a frontend
already treats "" like NULL.

## Context and evidence

- IP-0006 feature review. Matters for the 5d Users console.

## Discussion

- None yet.

## Open questions

- None.
