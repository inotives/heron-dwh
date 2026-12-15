---
id: BL-0004
title: Ensure egress network exists and add docker-proxy healthcheck for Phase 2
type: idea
status: promoted
created_at: 2026-12-13T10:05:00Z
source: T-0005 reviewer handoff 1
promoted_to: IP-0003
---

# BL-0004: Ensure egress network exists and add docker-proxy healthcheck for Phase 2

## Description

Compose creates a network only when a service joins it. No persistent service joins the D18 `egress` network, so `heron_egress` does not exist after `docker compose up`. Phase 2 ingestion workers launched by the orchestrator need it. The orchestrator should create the network or check for it at startup.

`docker-proxy` has no healthcheck, so `backend` waits only for `service_started`. Add `wget -q -O /dev/null http://127.0.0.1:2375/_ping` (the image has `wget`) and switch `backend` to `service_healthy` once the backend calls Docker.

## Context and evidence

- Phase 0, T-0005 reviewer handoff 1 (local workflow record).

- T-0007 found that after a network option change, a plain `docker compose up -d` (Compose v5.5) recreates the network but reattaches `db` without its service alias, so `migrate` fails with a DNS error. Any Phase 2 network change must document `docker compose down` (without `-v`), then `up`. This corrects a T-0006 review note.

## Discussion

- [2026-12-15] The human chose "Promote, orchestrator creates (Recommended)" for Phase 2. The orchestrator finds the project's networks by Compose labels and creates `egress` when it is missing; `docker-proxy` gets a `/_ping` healthcheck and `backend` waits for `service_healthy`. Promoted into IP-0003; the IP is canonical from here.

## Open questions

- Resolved in IP-0003: the orchestrator creates `egress` with Compose project labels.
