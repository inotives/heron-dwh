"""Yahoo Finance connector with a mocked yfinance ticker (IP-0003 T-0004)."""

import logging
import math
from datetime import UTC, datetime
from uuid import uuid4

import pandas as pd
import pytest

from src.sources.base import AssetTarget, FetchWindow, SourceError
from src.sources.yahoo_finance.connector import YahooFinanceSource

WINDOW = FetchWindow.trailing(5, datetime(2026, 12, 15, 12, tzinfo=UTC))
AAPL = AssetTarget(asset_id=uuid4(), symbol="AAPL", external_id="AAPL", base_currency="USD")


def _frame(rows: int = 2, **overrides) -> pd.DataFrame:
    index = pd.DatetimeIndex(
        [
            pd.Timestamp("2026-12-11", tz="America/New_York") + pd.Timedelta(days=i)
            for i in range(rows)
        ],
        name="Date",
    )
    data = {
        "Open": [190.5 + i for i in range(rows)],
        "High": [195.0 + i for i in range(rows)],
        "Low": [189.0 + i for i in range(rows)],
        "Close": [194.25 + i for i in range(rows)],
        "Adj Close": [194.0 + i for i in range(rows)],
        "Volume": [50_000_000 + i for i in range(rows)],
        **overrides,
    }
    return pd.DataFrame(data, index=index)


class FakeTicker:
    def __init__(self, outcome, metadata=None) -> None:
        self.outcome = outcome
        self.history_metadata = metadata or {}
        self.calls: list[dict] = []

    def history(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class Factory:
    def __init__(self, *tickers: FakeTicker) -> None:
        self.tickers = list(tickers)
        self.symbols: list[str] = []

    def __call__(self, symbol: str) -> FakeTicker:
        self.symbols.append(symbol)
        return self.tickers.pop(0)


def _source(factory: Factory, sleeps: list | None = None) -> YahooFinanceSource:
    sleeps = [] if sleeps is None else sleeps
    clock = iter(range(0, 10_000)).__next__
    return YahooFinanceSource(ticker_factory=factory, sleep=sleeps.append, clock=clock)


def test_fetch_converts_the_frame_to_json_rows() -> None:
    ticker = FakeTicker(
        _frame(Volume=[1, math.nan], Open=[math.nan, 2.5]),
        metadata={"currency": "USD", "symbol": "AAPL", "regularMarketPrice": 1.0, "x": None},
    )
    factory = Factory(ticker)
    source = _source(factory)
    record = source.validate(source.fetch(AAPL, WINDOW))
    assert factory.symbols == ["AAPL"]
    call = ticker.calls[0]
    assert call["start"] == "2026-12-10"
    assert call["end"] == "2026-12-16"
    assert call["interval"] == "1d"
    assert call["auto_adjust"] is False
    assert "raise_errors" not in call  # deprecated; the config flag is set instead
    rows = record.payload["rows"]
    assert rows[0] == {
        "date": "2026-12-11",
        "open": None,
        "high": 195,
        "low": 189,
        "close": 194.25,
        "adj_close": 194,
        "volume": 1,
    }
    assert rows[1]["volume"] is None
    assert record.payload["metadata"] == {"currency": "USD", "symbol": "AAPL"}
    assert record.points == 2
    assert record.request_params == {
        "start": "2026-12-10",
        "end": "2026-12-16",
        "interval": "1d",
        "auto_adjust": False,
        "days": 5,
    }


def test_retries_then_succeeds() -> None:
    factory = Factory(
        FakeTicker(RuntimeError("throttled")),
        FakeTicker(_frame(0)),
        FakeTicker(_frame()),
    )
    sleeps: list[float] = []
    record = _source(factory, sleeps).fetch(AAPL, WINDOW)
    assert len(factory.symbols) == 3
    assert record.payload["rows"]
    assert 5.0 in sleeps and 15.0 in sleeps


def test_fails_after_three_attempts_without_logging_error_text(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    factory = Factory(*(FakeTicker(ValueError("secret-detail")) for _ in range(3)))
    with pytest.raises(SourceError) as info:
        _source(factory).fetch(AAPL, WINDOW)
    assert info.value.code == "vendor_unavailable"
    assert "secret-detail" not in caplog.text
    assert "ValueError" in caplog.text


def test_paces_tickers() -> None:
    factory = Factory(FakeTicker(_frame()), FakeTicker(_frame()))
    sleeps: list[float] = []
    source = _source(factory, sleeps)
    source.fetch(AAPL, WINDOW)
    source.fetch(AAPL, WINDOW)
    assert sleeps == [1.0]  # 2 s pacing, 1 s of fake clock already passed


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"rows": "x"}, "invalid_response"),
        ({"rows": []}, "empty_response"),
        ({"rows": [{"date": 1}]}, "invalid_response"),
        ({"rows": [{"date": "2026-12-11", "close": "1"}]}, "invalid_response"),
        ({"rows": [{"date": "2026-12-11", "close": None}]}, "empty_response"),
    ],
)
def test_validate_checks_the_shape(payload: dict, code: str) -> None:
    record = _source(Factory(FakeTicker(_frame()))).fetch(AAPL, WINDOW)
    bad = type(record)(**{**record.__dict__, "payload": payload})
    with pytest.raises(SourceError) as info:
        YahooFinanceSource().validate(bad)
    assert info.value.code == code


def test_empty_results_after_retries_are_empty_response() -> None:
    factory = Factory(*(FakeTicker(_frame(0)) for _ in range(3)))
    with pytest.raises(SourceError) as info:
        _source(factory).fetch(AAPL, WINDOW)
    assert info.value.code == "empty_response"


def test_a_changed_yfinance_api_is_not_retried() -> None:
    factory = Factory(FakeTicker(TypeError("unexpected keyword")), FakeTicker(_frame()))
    with pytest.raises(TypeError):
        _source(factory).fetch(AAPL, WINDOW)
    assert len(factory.symbols) == 1
