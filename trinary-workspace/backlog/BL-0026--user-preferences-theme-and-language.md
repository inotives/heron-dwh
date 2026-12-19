---
id: BL-0026
title: User preferences for color scheme and language
type: idea
status: open
created_at: 2026-12-19T09:00:00Z
source: Phase 5 wireframe review (human request)
promoted_to: null
---

# BL-0026: User preferences for color scheme and language

## Description

Add a Preferences tab to Account settings, between Profile and Access tokens.

- Color scheme: System, Dark (default) or Light. Light uses light grey
  surfaces with the same purple and cyan accents. The choice applies at once
  and is stored per user, so it follows the user to any browser.
- Language: English only for now. The UI keeps its strings in one place so
  other languages, such as Chinese, can follow. Times stay in UTC.

## Context and evidence

- Wireframes: Account settings, Preferences tab.
- Phase 5 designs the dark theme only (IP-0006 D-f). A light theme needs its
  own validated chart colors and contrast checks.
- Phase 5 shows the tab as a placeholder.

## Discussion

- [2026-12-19] Human: "add preference tab which contained things like color
  scheme (system, dark, light), Localization (Chinese / Eng / Etc..) for now
  only eng."

## Open questions

- Store preferences on the user row (Alembic migration) or in a separate
  table?
- Which i18n approach for Next.js, and when does the second language land?
