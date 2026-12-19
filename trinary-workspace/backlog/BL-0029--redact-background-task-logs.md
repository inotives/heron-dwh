---
id: BL-0029
title: Redact exception logs from background tasks
type: bug
status: open
created_at: 2026-12-19T12:10:00Z
source: IP-0006 T-0002 review (pre-existing finding)
promoted_to: null
---

# BL-0029: Redact exception logs from background tasks

## Description

The orchestrator, scheduler and coordinator log exceptions with
`logger.exception`, without redaction. A driver or Docker error message can
carry a connection detail or secret. Request paths are redacted since
IP-0006 (BL-0015); background tasks are not.

## Context and evidence

- IP-0006 T-0002 review: BL-0015 covered only request paths.
- `src/core/redaction.py` has `Redactor` and `settings_secret_values`.

## Discussion

- None yet.

## Open questions

- Install the redactor as a logging filter on the root handlers (covers every
  logger, including FastMCP's own tool-error traceback), or redact per call?
