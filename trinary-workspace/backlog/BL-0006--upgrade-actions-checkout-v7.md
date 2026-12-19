---
id: BL-0006
title: Refresh GitHub Actions pins (checkout v7, SHA pins, pnpm/setup)
type: idea
status: promoted
created_at: 2026-12-13T12:24:00Z
source: T-0007 worker handoff 1
promoted_to: IP-0006
---

# BL-0006: Refresh GitHub Actions pins (checkout v7, SHA pins, pnpm/setup)

## Description

`actions/checkout` v7 is the latest major. `ci.yml`, `secret-scan.yml` and `backlog-issues.yml` still use `@v6`. Upgrade them together in one change, and keep `persist-credentials: false` where it is set.

Also from the T-0007 review:

- Consider SHA-pinning third-party actions (`astral-sh/setup-uv`, pnpm) with version comments. `setup-uv` publishes no floating major tags.
- `pnpm/action-setup` points to its successor `pnpm/setup`, which has renamed inputs.
- The spec still says "Python 3.13+" at lines 11 and 259; the project uses 3.14.

## Context and evidence

- Phase 0, T-0007 worker handoff 1 and reviewer handoff 1 (local workflow records).

## Discussion

- None yet.
- [2026-12-19] Human chose to include this item in Phase 5a (IP-0006).
- [2026-12-19] IP-0006 T-0004: checkout v7 and SHA pins done; the switch to `pnpm/setup` (renamed inputs) is deferred, `pnpm/action-setup` v6.1.1 stays pinned.

## Open questions

- Does any v7 input or default change affect the gitleaks scan, which needs full history?
