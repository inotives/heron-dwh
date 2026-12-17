---
id: BL-0018
title: Keep one Yahoo adjustment basis across ingestion batches
type: bug
status: open
created_at: 2026-12-17T17:00:00Z
source: IP-0005 feature review (Pre-existing; human chose document + backlog)
promoted_to: null
---

# BL-0018: Keep one Yahoo adjustment basis across ingestion batches

## Description

Yahoo restates an asset's whole price history after every split or dividend:
`Close` is split-adjusted and `Adj Close` is split- and dividend-adjusted, both
on the basis of the latest corporate action. A regular Yahoo run re-fetches
only a trailing window (`INGEST_LOOKBACK_DAYS`, default 30), `raw` is
append-only, and `stg_yahoo_finance__ohlcv` keeps the latest batch per day.
Days older than the window therefore keep the basis of the batch that last
loaded them.

After a split, `close` and `adjusted_close` jump at the window boundary
instead of on the split day; after a dividend there is a small step. Every
multi-batch figure on `adjusted_close` is affected: 90-day and YTD returns,
the 52-week range, compare total return, drawdown, correlation and the
rebased series.

## Context and evidence

- Found by the IP-0005 feature review; confirmed on 2026-12-17: yfinance
  `history(auto_adjust=False)` shows no jump for NVDA across its 10:1 split
  on 2024-06-10 (`Close` about 122 before and after).
- Recorded as a known limit in spec D47, the README and docs/mcp-clients.md.
- Workaround: after a split or dividend, trigger Yahoo with `{"days": 365}`.
- The integration fixtures do not model Yahoo's restatement, so no test
  catches this today.

## Options

- Rebase older rows in the intermediate layer: for each asset, scale earlier
  batches by the ratio of the newest batch's `adj_close` to theirs on an
  overlapping day.
- Detect a changed factor on the overlap during ingestion (or from yfinance
  `actions`) and re-fetch the full history for that asset.
- Store Yahoo's unadjusted prices plus the split and dividend events and
  compute adjustments in dbt.

## Discussion

## Open questions

- Which basis should history older than 365 days use?
- Should the fix include a test that models Yahoo's restatement across two
  batches?
