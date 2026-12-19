---
id: BL-0030
title: Set persist-credentials false on every checkout
type: bug
status: open
created_at: 2026-12-19T13:20:00Z
source: IP-0006 T-0004 review (pre-existing finding)
promoted_to: null
---

# BL-0030: Set persist-credentials false on every checkout

## Description

`secret-scan.yml` and both jobs of `backlog-issues.yml` check out without
`persist-credentials: false`, so the job token stays in `.git/config` for
the rest of the job. `ci.yml` already sets it. Set it everywhere unless a
step needs git credentials.

## Context and evidence

- IP-0006 T-0004 review. Low risk: both workflows run only trusted repo
  scripts and use no `pull_request_target`.

## Discussion

- None yet.

## Open questions

- Does the `sync` job need git credentials, or only `GITHUB_TOKEN` for `gh`?
