---
id: BL-0014
title: Phase 2 end-to-end test assumes the last log line is the result
type: bug
status: open
created_at: 2026-12-16T00:45:00Z
source: IP-0004 feature review, round 1 (Pre-existing)
promoted_to: null
---

# BL-0014: Phase 2 end-to-end test assumes the last log line is the result

## Description

`backend/tests/integration/test_phase2_exit_criteria.py` asserts that the last stored log line of an ingestion job is the stdout result line. stdout and stderr share one `seq`, and Docker does not order lines across the two streams, so a final stderr line can be stored after the result. The test can then fail although the job is correct. It should read the last stdout line, as the orchestrator does (D34).

## Context and evidence

- The same assumption failed IP-0004 verify run 1 in the Phase 3 dbt test; that test was fixed in IP-0004.
- The Phase 2 assertion has not failed so far.

## Discussion

- None yet.

## Open questions

- None.
