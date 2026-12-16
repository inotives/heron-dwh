"""CoinGecko catalogue connector with a mocked HTTP transport (IP-0004 T-0004).

A coingecko run fetches /coins/list?include_platform=true and
/asset_platforms (IP-0004 D-o). These tests keep the IP-0003 transport rules:
key in a header only, pacing, retries, fixed error codes, no redirects, no key
or body in logs, and a streaming size cap.
"""

import json
import logging

import httpx
import pytest

from src.sources.base import CatalogueRecord, SourceError
from src.sources.coingecko.connector import (
    COINS_TABLE,
    KEY_HEADER,
    PLATFORMS_TABLE,
    CoinGeckoSource,
)

FAKE_KEY = "test-secret-not-real-coingecko"
COINS = [
    {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "platforms": {}},
    {
        "id": "usd-coin",
        "symbol": "usdc",
        "name": "USDC",
        "platforms": {"ethereum": "0xa0b8", "solana": None},
    },
]
PLATFORMS = [
    {"id": "ethereum", "chain_identifier": 1, "name": "Ethereum", "native_coin_id": "ethereum"},
    {"id": "solana", "chain_identifier": None, "name": "Solana", "native_coin_id": "solana"},
]


class Recorder:
    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _json(body, status: int = 200, **headers) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(), headers=headers)


def _source(recorder: Recorder, key: str = FAKE_KEY, sleeps: list | None = None):
    sleeps = [] if sleeps is None else sleeps
    clock = iter(range(0, 10_000, 1)).__next__
    return CoinGeckoSource(
        api_key=key,
        base_url="http://vendor.test/api/v3",
        transport=httpx.MockTransport(recorder),
        sleep=sleeps.append,
        clock=clock,
    )


def _fetch(source: CoinGeckoSource) -> list[CatalogueRecord]:
    return [source.validate_catalogue(r) for r in source.fetch_catalogues()]


def test_fetches_both_catalogues_with_header_key() -> None:
    recorder = Recorder(_json(COINS), _json(PLATFORMS))
    coins, platforms = _fetch(_source(recorder))
    first, second = recorder.requests
    assert first.url.path == "/api/v3/coins/list"
    assert dict(first.url.params) == {"include_platform": "true"}
    assert second.url.path == "/api/v3/asset_platforms"
    assert dict(second.url.params) == {}
    for request in recorder.requests:
        assert request.headers[KEY_HEADER] == FAKE_KEY
        assert FAKE_KEY not in str(request.url)
    assert (coins.raw_table, coins.rows, coins.payload) == (COINS_TABLE, 2, COINS)
    assert coins.request_params == {"path": "/coins/list", "include_platform": "true"}
    assert (platforms.raw_table, platforms.rows) == (PLATFORMS_TABLE, 2)
    assert platforms.request_params == {"path": "/asset_platforms"}


def test_never_calls_market_chart() -> None:
    recorder = Recorder(_json(COINS), _json(PLATFORMS))
    _fetch(_source(recorder))
    assert all("market_chart" not in r.url.path for r in recorder.requests)


def test_keyless_sends_no_key_header_and_paces_slower() -> None:
    recorder = Recorder(_json(COINS), _json(PLATFORMS))
    sleeps: list[float] = []
    _fetch(_source(recorder, key="", sleeps=sleeps))
    assert all(KEY_HEADER not in r.headers for r in recorder.requests)
    assert sleeps and sleeps[0] > 5  # keyless pacing is 10 s between requests


def test_retries_rate_limit_and_server_errors() -> None:
    recorder = Recorder(
        _json({}, 429, **{"retry-after": "7"}), _json({}, 503), _json(COINS), _json(PLATFORMS)
    )
    sleeps: list[float] = []
    coins, _ = _fetch(_source(recorder, sleeps=sleeps))
    assert coins.rows == 2
    assert len(recorder.requests) == 4
    assert 7.0 in sleeps


@pytest.mark.parametrize(
    ("responses", "code"),
    [
        ((_json({}, 500), _json({}, 502), _json({}, 503)), "vendor_unavailable"),
        ((_json({}, 429), _json({}, 429), _json({}, 429)), "rate_limited"),
        (
            (httpx.ConnectError("boom"), httpx.ReadTimeout("slow"), httpx.ConnectError("x")),
            "vendor_unavailable",
        ),
        ((_json({"error": "not found"}, 404),), "vendor_not_found"),
        ((_json({"error": "bad"}, 400),), "vendor_http_error"),
        ((_json({"error": "no"}, 401),), "vendor_http_error"),
    ],
)
def test_failures_raise_fixed_codes(responses, code: str) -> None:
    source = _source(Recorder(*responses))
    with pytest.raises(SourceError) as info:
        source.fetch_catalogues()
    assert info.value.code == code
    assert str(info.value) == code


def test_second_endpoint_failure_fails_the_whole_fetch() -> None:
    source = _source(Recorder(_json(COINS), *[_json({}, 500)] * 3))
    with pytest.raises(SourceError) as info:
        source.fetch_catalogues()
    assert info.value.code == "vendor_unavailable"


@pytest.mark.parametrize(
    "content",
    [b"not json", b'[{"id": "x", "symbol": "x", "name": NaN}]', b'{"coins": []}'],
)
def test_unparseable_or_non_array_bodies_are_invalid(content: bytes) -> None:
    source = _source(Recorder(httpx.Response(200, content=content)))
    with pytest.raises(SourceError) as info:
        source.fetch_catalogues()
    assert info.value.code == "invalid_response"


@pytest.mark.parametrize(
    ("coins", "code"),
    [
        (["bitcoin"], "invalid_response"),
        ([{"id": "bitcoin", "symbol": "btc"}], "invalid_response"),
        ([{"id": 1, "symbol": "btc", "name": "Bitcoin"}], "invalid_response"),
        ([{**COINS[0], "platforms": ["ethereum"]}], "invalid_response"),
        ([{**COINS[0], "platforms": {"ethereum": 5}}], "invalid_response"),
        ([], "empty_response"),
    ],
)
def test_validate_checks_the_coin_shape(coins: list, code: str) -> None:
    source = _source(Recorder(_json(coins), _json(PLATFORMS)))
    coin_record = source.fetch_catalogues()[0]
    with pytest.raises(SourceError) as info:
        source.validate_catalogue(coin_record)
    assert info.value.code == code


@pytest.mark.parametrize(
    ("platforms", "code"),
    [([{"name": "No id"}], "invalid_response"), ([], "empty_response")],
)
def test_validate_checks_the_platform_shape(platforms: list, code: str) -> None:
    source = _source(Recorder(_json(COINS), _json(platforms)))
    platform_record = source.fetch_catalogues()[1]
    with pytest.raises(SourceError) as info:
        source.validate_catalogue(platform_record)
    assert info.value.code == code


def test_validate_refuses_an_unknown_table() -> None:
    record = CatalogueRecord(raw_table="coingecko_market_chart", request_params={}, payload=[{}])
    with pytest.raises(SourceError):
        _source(Recorder()).validate_catalogue(record)


def test_nul_characters_are_stripped_and_counted() -> None:
    coins = [{"id": "a\u0000b", "symbol": "x", "name": "n\u0000", "platforms": {}}]
    coin_record, _ = _fetch(_source(Recorder(_json(coins), _json(PLATFORMS))))
    assert coin_record.payload[0]["id"] == "ab"
    assert coin_record.nul_stripped == 2


def test_redirects_are_not_followed() -> None:
    recorder = Recorder(httpx.Response(302, headers={"location": "http://elsewhere.test/"}))
    with pytest.raises(SourceError) as info:
        _source(recorder).fetch_catalogues()
    assert info.value.code == "vendor_http_error"
    assert len(recorder.requests) == 1


def test_logs_never_hold_the_key_or_body(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    recorder = Recorder(
        _json({"error": "secret-body"}, 500),
        httpx.ConnectError(f"failed with {FAKE_KEY}"),
        _json({"error": "secret-body"}, 400),
    )
    with pytest.raises(SourceError):
        _source(recorder).fetch_catalogues()
    assert FAKE_KEY not in caplog.text
    assert "secret-body" not in caplog.text


def test_oversized_bodies_are_refused_while_streaming(monkeypatch) -> None:
    import src.sources.coingecko.connector as connector

    monkeypatch.setattr(connector, "MAX_RESPONSE_BYTES", 64)
    source = _source(Recorder(_json(COINS * 10)))
    with pytest.raises(SourceError) as info:
        source.fetch_catalogues()
    assert info.value.code == "invalid_response"


def test_retry_after_is_not_slept_after_the_last_attempt() -> None:
    limited = [_json({}, 429, **{"retry-after": "7"}) for _ in range(3)]
    sleeps: list[float] = []
    with pytest.raises(SourceError):
        _source(Recorder(*limited), sleeps=sleeps).fetch_catalogues()
    assert sleeps.count(7.0) == 2
