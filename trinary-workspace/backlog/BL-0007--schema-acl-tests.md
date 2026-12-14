---
id: BL-0007
title: Assert schema-level ACLs in the integration suite
type: idea
status: open
created_at: 2026-12-14T03:07:00Z
source: IP-0002 T-0001 reviewer handoff 1
promoted_to: null
---

# BL-0007: Assert schema-level ACLs in the integration suite

## Description

The integration suite checks table ACLs and per-role access, but no test asserts the ACL of each schema (`pg_namespace.nspacl`) on its own. A wrongly added `GRANT USAGE ON SCHEMA auth` to a role that should be denied would not fail any test by itself, because table ACLs still block access. A schema ACL test would catch that widening directly.

## Context and evidence

- IP-0002 T-0001 reviewer handoff 1: a grant-widening probe (`GRANT SELECT ON auth.users TO mcp_reader`) was caught only by the table ACL test, because missing schema `USAGE` also blocked access.

## Discussion

- None yet.

## Open questions

- Should the test cover all 7 schemas, with the expected ACL per schema taken from spec 5.1?
