---
id: BL-0009
title: Declare httpx2 as a backend dev dependency
type: idea
status: open
created_at: 2026-12-14T12:14:00Z
source: IP-0002 T-0005 reviewer handoff 1
promoted_to: null
---

# BL-0009: Declare httpx2 as a backend dev dependency

## Description

`backend/tests/integration/test_mcp.py` imports `httpx2` directly, but it is only present as a transitive dependency of `fastmcp`. Add it to the backend dev dependency group so the tests do not break if `fastmcp` drops it.

## Context and evidence

- IP-0002 T-0005 reviewer handoff 1 (local workflow record).

## Discussion

- None yet.

## Open questions

- None.
