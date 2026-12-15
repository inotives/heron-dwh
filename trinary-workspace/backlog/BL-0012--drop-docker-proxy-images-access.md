---
id: BL-0012
title: Drop IMAGES access from docker-proxy if the orchestrator never needs it
type: idea
status: open
created_at: 2026-12-15T02:10:00Z
source: IP-0003 T-0005 independent review, round 1 (Pre-existing)
promoted_to: null
---

# BL-0012: Drop IMAGES access from docker-proxy if the orchestrator never needs it

## Description

`docker-compose.yml` sets `IMAGES: 1` on `docker-proxy`, and the spec lists `IMAGES` among the exposed sections. The Phase 2 orchestrator makes no image API calls: it creates, starts, follows, waits for, kills and removes containers, and lists, creates and connects networks. Removing `IMAGES` narrows the Docker API the backend can reach.

## Context and evidence

- The IP-0003 T-0005 review checked the `tecnativa/docker-socket-proxy` rules against every call the orchestrator makes; none is under `/images`.
- The spec's service description names `IMAGES`, so removing it is a spec change.

## Discussion

- None yet.

## Open questions

- Will Phase 3 (dbt workers) or a later phase need an image call, such as checking that the worker image exists before launch?
