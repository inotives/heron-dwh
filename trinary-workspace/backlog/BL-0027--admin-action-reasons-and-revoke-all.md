---
id: BL-0027
title: Reasons for admin user actions and revoke-all tokens
type: idea
status: open
created_at: 2026-12-19T09:15:00Z
source: Phase 5 wireframe review (human request)
promoted_to: null
---

# BL-0027: Reasons for admin user actions and revoke-all tokens

## Description

On the Users page, every admin action opens a confirmation dialog that asks
for an optional reason and for the target typed again: reset password, turn an account
off or on, change role, revoke one token, and revoke all of a user's tokens.
Store the reason with the action in the audit log, and add one call that
revokes all of a user's tokens at once.

## Context and evidence

- Wireframes: Users (super admin) artboard.
- The admin API already covers create, `PATCH /users/{id}` (role, active,
  password), listing a user's tokens and revoking one token
  (`backend/src/api/v1/admin.py`). It takes no reason and has no revoke-all.
- Phase 5 can build the dialogs over the existing endpoints; the reason field
  is a placeholder until the backend stores it.

## Discussion

- [2026-12-19] Human (canvas comment): icon buttons for password reset,
  turning an account off and changing role, each with a dialog for double
  confirmation and a reason; admins revoke a user's tokens one by one or all
  at once, with a reason.
- [2026-12-19] Human: the reason is optional.

## Open questions

- Should revoke-all run in one transaction and write one audit row or one per
  token?
