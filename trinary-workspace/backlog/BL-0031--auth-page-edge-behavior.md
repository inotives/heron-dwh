---
id: BL-0031
title: Align page-guard edge behavior (signed-in /login, notFound status)
type: bug
status: open
created_at: 2026-12-19T14:10:00Z
source: IP-0006 T-0005 review (pre-existing findings)
promoted_to: null
---

# BL-0031: Align page-guard edge behavior (signed-in /login, notFound status)

## Description

- A signed-in user who opens `/login` sees the sign-in form instead of
  going to their landing page.
- `requireRole` answers a too-low role with `notFound()` inside Suspense;
  with `cacheComponents` the status is 200 with not-found content, while
  `proxy.ts` answers 307. No content leaks, but the two layers differ.

## Context and evidence

- IP-0006 T-0005 review. Both behaviors date from Phase 1.

## Discussion

- None yet.

## Open questions

- Should `/login` with a valid session redirect, or offer "continue as …"?
