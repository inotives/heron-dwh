"""CoinGecko connector with a mocked HTTP transport (IP-0003 T-0004)."""

import json
import logging
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from src.sources.base import AssetTarget, FetchWindow, SourceError
from src.sources.coingecko.connector import KEY_HEADER, CoinGeckoSource

FAKE_KEY = "test-secret-not-real-coingecko"
WINDOW = FetchWindow.trailing(30, datetime(2026, 12, 15, 12, tzinfo=UTC))
BTC = AssetTarget(asset_id=uuid4(), symbol="BTC", external_id="bitcoin", base_currency="USD")
GOOD = {
    "prices": [[1765756800000, 101000.5], [1765843200000, 102000.25]],
    "market_caps": [[1765756800000, 2.0e12], [1765843200000, 2.1e12]],
    "total_volumes": [[1765756800000, 3.0e10], [1765843200000, None]],
}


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


def test_fetch_requests_daily_market_chart_with_header_key() -> None:
    recorder = Recorder(_json(GOOD))
    source = _source(recorder)
    record = source.validate(source.fetch(BTC, WINDOW))
    request = recorder.requests[0]
    assert request.url.path == "/api/v3/coins/bitcoin/market_chart"
    assert dict(request.url.params) == {"vs_currency": "usd", "days": "30", "interval": "daily"}
    assert request.headers[KEY_HEADER] == FAKE_KEY
    assert FAKE_KEY not in str(request.url)
    assert record.payload == GOOD
    assert record.points == 2
    assert record.asset_id == BTC.asset_id
    assert record.request_params["days"] == 30
    assert record.request_params["window"]["start"] == "2026-11-15"


def test_keyless_sends_no_key_header_and_paces_slower() -> None:
    recorder = Recorder(_json(GOOD), _json(GOOD))
    sleeps: list[float] = []
    source = _source(recorder, key="", sleeps=sleeps)
    source.fetch(BTC, WINDOW)
    source.fetch(BTC, WINDOW)
    assert KEY_HEADER not in recorder.requests[0].headers
    assert sleeps and sleeps[0] > 5  # keyless pacing is 10 s between requests


def test_retries_rate_limit_and_server_errors() -> None:
    recorder = Recorder(_json({}, 429, **{"retry-after": "7"}), _json({}, 503), _json(GOOD))
    sleeps: list[float] = []
    source = _source(recorder, sleeps=sleeps)
    assert source.validate(source.fetch(BTC, WINDOW)).points == 2
    assert len(recorder.requests) == 3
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
        ((_json({"error": "coin not found"}, 404),), "vendor_not_found"),
        ((_json({"error": "bad"}, 400),), "vendor_http_error"),
        ((_json({"error": "no"}, 401),), "vendor_http_error"),
    ],
)
def test_failures_raise_fixed_codes(responses, code: str) -> None:
    source = _source(Recorder(*responses))
    with pytest.raises(SourceError) as info:
        source.fetch(BTC, WINDOW)
    assert info.value.code == code
    assert str(info.value) == code


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"not json", "invalid_response"),
        (b'{"prices": [[1, NaN]], "market_caps": [], "total_volumes": []}', "invalid_response"),
        (b"[1, 2]", "invalid_response"),
    ],
)
def test_unparseable_bodies_are_invalid(content: bytes, code: str) -> None:
    source = _source(Recorder(httpx.Response(200, content=content)))
    with pytest.raises(SourceError) as info:
        source.fetch(BTC, WINDOW)
    assert info.value.code == code


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"prices": []}, "invalid_response"),
        ({**GOOD, "prices": "x"}, "invalid_response"),
        ({**GOOD, "prices": [[1, 2, 3]]}, "invalid_response"),
        ({**GOOD, "prices": [["t", 2]]}, "invalid_response"),
        ({**GOOD, "prices": [[1, "2"]]}, "invalid_response"),
        ({**GOOD, "prices": [[True, 2]]}, "invalid_response"),
        ({**GOOD, "prices": []}, "empty_response"),
    ],
)
def test_validate_checks_the_shape(payload: dict, code: str) -> None:
    source = _source(Recorder(_json(payload)))
    with pytest.raises(SourceError) as info:
        source.validate(source.fetch(BTC, WINDOW))
    assert info.value.code == code


def test_nul_characters_are_stripped_and_counted() -> None:
    body = {**GOOD, "note": "a\u0000b", "n\u0000k": ["\u0000"]}
    source = _source(Recorder(_json(body)))
    record = source.validate(source.fetch(BTC, WINDOW))
    assert record.payload["note"] == "ab"
    assert record.payload["nk"] == [""]
    assert record.nul_stripped == 3


def test_external_id_stays_one_path_segment() -> None:
    recorder = Recorder(_json(GOOD))
    odd = AssetTarget(asset_id=uuid4(), symbol="X", external_id="a/../b?c", base_currency="USD")
    _source(recorder).fetch(odd, WINDOW)
    assert recorder.requests[0].url.raw_path.startswith(b"/api/v3/coins/a%2F..%2Fb%3Fc/")


def test_redirects_are_not_followed() -> None:
    recorder = Recorder(httpx.Response(302, headers={"location": "http://elsewhere.test/"}))
    with pytest.raises(SourceError) as info:
        _source(recorder).fetch(BTC, WINDOW)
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
        _source(recorder).fetch(BTC, WINDOW)
    assert FAKE_KEY not in caplog.text
    assert "secret-body" not in caplog.text


def test_oversized_bodies_are_refused_while_streaming(monkeypatch) -> None:
    import src.sources.coingecko.connector as connector

    monkeypatch.setattr(connector, "MAX_RESPONSE_BYTES", 64)
    source = _source(Recorder(_json({**GOOD, "pad": "x" * 200})))
    with pytest.raises(SourceError) as info:
        source.fetch(BTC, WINDOW)
    assert info.value.code == "invalid_response"


def test_retry_after_is_not_slept_after_the_last_attempt() -> None:
    limited = [_json({}, 429, **{"retry-after": "7"}) for _ in range(3)]
    sleeps: list[float] = []
    with pytest.raises(SourceError):
        _source(Recorder(*limited), sleeps=sleeps).fetch(BTC, WINDOW)
    assert sleeps.count(7.0) == 2
