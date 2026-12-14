---
id: BL-0005
title: Run Docker integration tests in CI with engine check and test-only image tag
type: idea
status: open
created_at: 2026-12-13T12:10:00Z
source: T-0006 reviewer handoff 1
promoted_to: null
---

# BL-0005: Run Docker integration tests in CI with engine check and test-only image tag

## Description

The `pytest -m integration` suite runs locally only (Phase 0 CI is lean). When it moves to CI (Phase 5), the job should:

- confirm that the runner's Docker Engine is 28 or newer, and that the D18 isolated gateway mode holds there (the by-IP probes prove it);
- use a test-only image tag instead of retagging the shared `heron-backend:latest`.

## Context and evidence

- Phase 0, T-0006 reviewer handoff 1 (local workflow record).
- The isolation was verified only on OrbStack (Docker 29.8.2). Docker Desktop and Linux with the nftables firewall backend are untested.

## Discussion

- [2026-12-14] From IP-0002 T-0006 review: before integration tests run in CI, run them with `--tb=short` (or redact headers in the test client). pytest's default long traceback prints frame arguments, so an unexpected httpx or `http.client` error could print a header dict holding a test session cookie or PAT; `-l`/`--showlocals` would print locals too.

## Open questions

- Does a GitHub-hosted runner's Docker Engine honor `com.docker.network.bridge.gateway_mode_ipv4: isolated`?
