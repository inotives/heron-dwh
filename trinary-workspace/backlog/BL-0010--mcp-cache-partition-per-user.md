---
id: BL-0010
title: Give the MCP principal a per-user cache partition before adding response caching
type: idea
status: open
created_at: 2026-12-14T12:55:00Z
source: IP-0002 T-0009 reviewer handoff 1
promoted_to: null
---

# BL-0010: Give the MCP principal a per-user cache partition before adding response caching

## Description

The `/mcp` Bearer check sets an MCP principal with an empty `token` field and the user id as `client_id` and `subject`. FastMCP's `ResponseCachingMiddleware` partitions its cache by a hash of `token`, so if that middleware is ever enabled, all users would share one cache partition. It is not enabled today. Before Phase 4 adds domain tools or caching, set `token` to a non-secret per-user value (for example the user id) or document why caching stays off.

## Context and evidence

- IP-0002 T-0009 reviewer handoff 1 (local workflow record).

## Discussion

- None yet.

## Open questions

- Will Phase 4 use FastMCP response caching at all?
