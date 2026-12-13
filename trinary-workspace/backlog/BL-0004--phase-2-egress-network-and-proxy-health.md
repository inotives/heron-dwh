---
id: BL-0004
title: Ensure egress network exists and add docker-proxy healthcheck for Phase 2
type: idea
status: open
created_at: 2026-12-13T10:05:00Z
source: T-0005 reviewer handoff 1
promoted_to: null
---

# BL-0004: Ensure egress network exists and add docker-proxy healthcheck for Phase 2

## Description

Compose creates a network only when a service joins it. No persistent service joins the D18 `egress` network, so `heron_egress` does not exist after `docker compose up`. Phase 2 ingestion workers launched by the orchestrator need it. The orchestrator should create the network or check for it at startup.

`docker-proxy` has no healthcheck, so `backend` waits only for `service_started`. Add `wget -q -O /dev/null http://127.0.0.1:2375/_ping` (the image has `wget`) and switch `backend` to `service_healthy` once the backend calls Docker.

## Context and evidence

- Phase 0, T-0005 reviewer handoff 1 (local workflow record).

## Discussion

- None yet.

## Open questions

- Should the orchestrator create `egress` with Compose project labels, or should a Compose-level placeholder declare it?
