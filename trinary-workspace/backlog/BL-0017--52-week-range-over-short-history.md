---
id: BL-0017
title: Show when the 52-week range covers less than 52 weeks of history
type: idea
status: open
created_at: 2026-12-17T16:00:00Z
source: IP-0005 real-data run on the dev stack
promoted_to: null
---

# BL-0017: Show when the 52-week range covers less than 52 weeks of history

## Description

`obt_agent_market_summary.high_52w` and `low_52w` are the highest and lowest
`adjusted_close` over the last 365 days of stored prices (D48). When an asset
has less than a year of prices, they cover only the days that exist, but the
names, the REST response and the MCP tool still say "52-week". A client or
agent can read a 30-day range as a 52-week range.

Returns behave differently: a return with no base price is `null`.

## Context and evidence

- Found on 2026-12-17 after a real Yahoo ingestion with the default 30-day
  window: every asset had `return_30d`, `return_90d` and `return_ytd` `null`,
  but non-null `high_52w` and `low_52w` from 30 days of data.
- Options: add the first price date in the window (for example
  `range_52w_start`) or a day count next to the range; return `null` when
  history is shorter than 365 days; or state the rule in the tool
  description only.

## Discussion

## Open questions

- Should `avg_volume_30d` and `volatility_30d` follow the same rule?
- Is a field better than `null`, so the partial range is still usable?
