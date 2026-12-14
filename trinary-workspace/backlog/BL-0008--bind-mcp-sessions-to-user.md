---
id: BL-0008
title: Bind MCP sessions to the user who created them
type: idea
status: promoted
created_at: 2026-12-14T12:14:00Z
source: IP-0002 T-0005 reviewer handoff 1
promoted_to: IP-0002
---

# BL-0008: Bind MCP sessions to the user who created them

## Description

`/mcp` re-authenticates every request, and tools use the current request's user. But an MCP session id is not tied to the user who created it, so a caller with any valid credential can reuse another user's session id (for example to open its event stream or end it). The MCP SDK already supports an owner check when the ASGI scope carries an authenticated user. Set it from the Bearer check so sessions are owner-bound before Phase 4 adds domain tools.

## Context and evidence

- IP-0002 T-0005 reviewer handoff 1 (local workflow record).
- Session ids are logged at INFO by the MCP SDK; consider lowering that logger or not relying on id secrecy.

## Discussion

- [2026-12-14] The human chose "Fix now as T-0009 (Recommended)". Promoted into IP-0002 as task T-0009; the IP is canonical from here.

## Open questions

- None. Settled: fix in Phase 1.
