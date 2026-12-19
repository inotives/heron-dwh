---
id: BL-0028
title: Audit log of user, token and settings actions
type: idea
status: open
created_at: 2026-12-19T09:25:00Z
source: Phase 5 wireframe review (human request)
promoted_to: null
---

# BL-0028: Audit log of user, token and settings actions

## Description

Record every security-relevant action in an append-only audit table and show
it to super admins on an Audit log page.

- Actions: user added, role changed, password reset, account turned off or
  on, token created or revoked (one or all), sign-in succeeded or failed,
  denied requests, manual loads and builds, schedule and parameter changes,
  custom source uploads.
- Each entry: UTC time, who did it (or "not signed in"), category, action,
  target, optional reason, outcome (succeeded or denied), the before and
  after values for changes, how it came in (browser session or token
  prefix), and the request ID.
- The page: search, filters for category, user, date range and outcome,
  newest first, 50 per page, a details row per entry, and CSV export.

## Context and evidence

- Wireframes: Audit log (super admin) artboard.
- Only `audit.job_runs` and `audit.job_logs` exist today; admin actions in
  `backend/src/api/v1/admin.py` are only written to the application log.
- Never store passwords, password hashes, token values or token hashes;
  show tokens by prefix only (AGENTS.md security rules).
- `app_writer` should get INSERT and SELECT only, so entries cannot be
  edited or deleted (D19 grant lifecycle, through Alembic).
- Stores the optional reason from BL-0027.
- Phase 5 builds the page as a placeholder.

## Discussion

- [2026-12-19] Human: "one last page i need for super admin, audit logs.
  that record all the actions related to user management, token management,
  etc".

## Open questions

- Retention: keep entries forever, or prune after a set number of days?
- Should failed sign-ins for unknown emails be recorded, given they may hold
  typos of real addresses?
