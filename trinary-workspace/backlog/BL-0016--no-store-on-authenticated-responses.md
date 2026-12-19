---
id: BL-0016
title: Send Cache-Control no-store on authenticated API responses
type: idea
status: promoted
created_at: 2026-12-17T15:00:00Z
source: IP-0005 T-0005 independent review (Pre-existing)
promoted_to: IP-0006
---

# BL-0016: Send Cache-Control no-store on authenticated API responses

## Description

Only the login response sets `Cache-Control: no-store`. Other authenticated
responses, including user, token and market data, set no cache header. The
Next.js proxy forwards the backend's `cache-control` only when one is
present, so a shared cache could keep an authenticated response.

## Context and evidence

- Found in the IP-0005 T-0005 review, which judged it pre-existing for every
  router.
- A middleware could set `no-store` on every response to a request that
  carried an `Authorization` header.

## Discussion
- [2026-12-19] Human chose to include this item in Phase 5a (IP-0006).

## Open questions

- Should it also apply to `/mcp`?
