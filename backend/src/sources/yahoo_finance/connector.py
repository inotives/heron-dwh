"""Yahoo Finance daily OHLCV through ``yfinance`` (best-effort, non-production, D13).

Yahoo has no official API, so the connector paces tickers 2 seconds apart and
retries each one up to 3 times with backoff. A run is still all-or-nothing
(IP-0003): a ticker that fails after its retries fails the run, and the next
run's trailing window fills the gap.

``yfinance`` gives a DataFrame, not the raw HTTP body, so the payload is that
frame as JSON rows (one per day, ``NaN`` as ``null``) plus a few fields of the
ticker's history metadata. Errors carry a fixed code; ``yfinance`` exception
text is never logged.
"""

import logging
import math
import time
from collections.abc import Callable
from typing import Any, ClassVar, Final

from src.sources import SourceName
from src.sources.base import (
    EMPTY_RESPONSE,
    INVALID_RESPONSE,
    VENDOR_UNAVAILABLE,
    AssetTarget,
    BaseSource,
    FetchWindow,
    RawRecord,
    Sleep,
    SourceError,
    is_finite_number,
    strip_nul,
)

logger = logging.getLogger(__name__)

PACING_SECONDS: Final = 2.0
ATTEMPTS: Final = 3
BACKOFF_SECONDS: Final = (5.0, 15.0)
TIMEOUT_SECONDS: Final = 30
COLUMNS: Final = {
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Adj Close": "adj_close",
    "Volume": "volume",
}
METADATA_KEYS: Final = (
    "symbol",
    "currency",
    "exchangeName",
    "exchangeTimezoneName",
    "instrumentType",
    "dataGranularity",
)


def _ticker(symbol: str):
    import yfinance  # imported lazily: heavy, and only ingestion workers need it

    # Raise on errors instead of returning an empty frame (replaces the
    # deprecated ``raise_errors`` argument).
    yfinance.config.debug.hide_exceptions = False
    return yfinance.Ticker(symbol)


def _number(value: Any) -> float | int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


class YahooFinanceSource(BaseSource):
    name: ClassVar[SourceName] = SourceName.YAHOO_FINANCE
    raw_table: ClassVar[str] = "yahoo_finance_ohlcv"

    def __init__(
        self,
        ticker_factory: Callable[[str], Any] = _ticker,
        sleep: Sleep = time.sleep,
        clock=time.monotonic,
    ) -> None:
        self._ticker_factory = ticker_factory
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def _pace(self) -> None:
        if self._last_request is not None:
            wait = PACING_SECONDS - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _history(self, asset: AssetTarget, window: FetchWindow):
        last_code = VENDOR_UNAVAILABLE
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(BACKOFF_SECONDS[attempt - 1])
            self._pace()
            try:
                ticker = self._ticker_factory(asset.external_id)
                frame = ticker.history(
                    start=window.start.isoformat(),
                    end=window.end_exclusive.isoformat(),
                    interval="1d",
                    auto_adjust=False,
                    actions=False,
                    timeout=TIMEOUT_SECONDS,
                )
                metadata = getattr(ticker, "history_metadata", None) or {}
            except TypeError:
                # A changed yfinance API is a bug, not a vendor outage: no retry.
                raise
            except Exception as exc:  # yfinance raises many types; text never logged
                logger.warning(
                    "yahoo_finance history failed for %s (%s), attempt %d",
                    asset.symbol,
                    type(exc).__name__,
                    attempt + 1,
                )
                last_code = VENDOR_UNAVAILABLE
                continue
            if frame is None or len(frame) == 0:
                last_code = EMPTY_RESPONSE
                logger.warning(
                    "yahoo_finance returned no rows for %s, attempt %d", asset.symbol, attempt + 1
                )
                continue
            return frame, metadata
        raise SourceError(last_code)

    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        frame, metadata = self._history(asset, window)
        try:
            rows = [
                {
                    "date": index.date().isoformat(),
                    **{key: _number(row.get(column)) for column, key in COLUMNS.items()},
                }
                for index, row in frame.iterrows()
            ]
        except AttributeError, TypeError, ValueError:
            raise SourceError(INVALID_RESPONSE) from None
        meta = {
            key: metadata.get(key)
            for key in METADATA_KEYS
            if isinstance(metadata, dict) and isinstance(metadata.get(key), str)
        }
        payload, nul_count = strip_nul({"interval": "1d", "metadata": meta, "rows": rows})
        return RawRecord(
            asset_id=asset.asset_id,
            external_id=asset.external_id,
            request_params={
                "start": window.start.isoformat(),
                "end": window.end_exclusive.isoformat(),
                "interval": "1d",
                "auto_adjust": False,
                "days": window.days,
            },
            payload=payload,
            nul_stripped=nul_count,
        )

    def validate(self, record: RawRecord) -> RawRecord:
        rows = record.payload.get("rows")
        if not isinstance(rows, list):
            raise SourceError(INVALID_RESPONSE)
        if not rows:
            raise SourceError(EMPTY_RESPONSE)
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                raise SourceError(INVALID_RESPONSE)
            for key in COLUMNS.values():
                value = row.get(key)
                if value is not None and not is_finite_number(value):
                    raise SourceError(INVALID_RESPONSE)
        if all(row.get("close") is None for row in rows):
            raise SourceError(EMPTY_RESPONSE)
        return RawRecord(**{**record.__dict__, "points": len(rows)})
