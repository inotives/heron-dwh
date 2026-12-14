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

- [2026-12-14] T-0009 worker and reviewer: `backend/src/mcp_app.py` now imports `mcp` directly, also only a transitive dependency of `fastmcp`. Consider declaring `mcp` as a direct runtime dependency in the same change.
- [2026-12-14] T-0009 reviewer: the MCP session-id log redactor depends on the exact `mcp` log wording. Declare `mcp` with a pinned version range and re-check the redactor tests on every `mcp` upgrade.

## Open questions

- None.
