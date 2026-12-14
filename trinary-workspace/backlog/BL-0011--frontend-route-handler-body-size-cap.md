---
id: BL-0011
title: Cap request body size on frontend login and proxy route handlers
type: idea
status: open
created_at: 2026-12-14T13:16:00Z
source: IP-0002 T-0006 worker handoff 1 and reviewer handoff 1
promoted_to: null
---

# BL-0011: Cap request body size on frontend login and proxy route handlers

## Description

The Next.js login route handler and the same-origin `/api/v1/*` proxy read request bodies without their own size limit and rely on framework defaults and backend validation. Add an explicit, small cap (for example a few hundred KB) and return `413` above it.

## Context and evidence

- IP-0002 T-0006 worker handoff 1 and reviewer handoff 1 (local workflow records).

## Discussion

- None yet.

## Open questions

- What limit fits the largest legitimate request (Phase 5 admin forms)?
