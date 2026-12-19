---
id: BL-0015
title: Return a generic 500 with a correlation ID and log the redacted detail
type: bug
status: promoted
created_at: 2026-12-17T15:00:00Z
source: IP-0005 T-0005 independent review (Pre-existing); T-0006 build
promoted_to: IP-0006
---

# BL-0015: Return a generic 500 with a correlation ID and log the redacted detail

## Description

The backend has no generic exception handler. An unexpected error, such as a
database error or a statement timeout, gets a plain `500 Internal Server
Error` with no correlation ID. Uvicorn logs the full traceback without
redaction. FastMCP does the same for unexpected tool errors: the client gets
a masked message, but the server logs the traceback. AGENTS.md asks for a
generic error with a correlation ID, and for the detail to be logged only
after redaction.

## Reproduction

- Steps to reproduce: make a REST route or an MCP tool raise an unexpected
  exception, for example a database error from the `mcp_reader` pool.
- Expected: the response carries a generic message and a correlation ID; the
  log line has the same ID and redacted detail.
- Actual: REST returns a bare `500`, and MCP returns a masked error; both log
  an unredacted traceback with no ID. SQLAlchemy error text includes the SQL.
  Bound parameters are hidden (`hide_parameters=True`).

## Context and evidence

- Found in the IP-0005 T-0005 review, which judged it pre-existing for every
  router. During T-0006 the same applies to `fastmcp.server.server`, which
  logs unexpected tool errors with `exc_info`.
- `src/core/redaction.py` already has a `Redactor` for worker lines. It is
  not used for application logs.

## Discussion
- [2026-12-19] Human chose to include this item in Phase 5a (IP-0006).

## Open questions

- Install one logging filter with the redactor on the root handlers, or
  handle errors per layer (FastAPI handler, FastMCP middleware)?
