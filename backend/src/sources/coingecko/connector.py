"""CoinGecko daily market chart (spec 5.2, IP-0003).

``GET /coins/{id}/market_chart?vs_currency=<cur>&days=N&interval=daily`` gives
daily ``prices``, ``market_caps`` and ``total_volumes`` for up to 365 days on
the Demo plan. The ``/range`` endpoint is not used: on the Demo plan it gives
hourly points for ranges under 90 days.

The optional Demo key goes only in the ``x-cg-demo-api-key`` header, never in
a URL. Without a key the connector paces requests more slowly. Errors carry a
fixed code; the response body, URL and headers are never logged.

``base_url`` is the test-only override; the worker passes it only when
``HERON_ALLOW_VENDOR_URL_OVERRIDE`` is true.
"""

import logging
import time
from typing import ClassVar, Final
from urllib.parse import quote

import httpx

from src.sources import SourceName
from src.sources.base import (
    EMPTY_RESPONSE,
    INVALID_RESPONSE,
    NOT_FOUND,
    RATE_LIMITED,
    VENDOR_HTTP_ERROR,
    VENDOR_UNAVAILABLE,
    AssetTarget,
    BaseSource,
    FetchWindow,
    RawRecord,
    Sleep,
    SourceError,
    is_finite_number,
    parse_json_strict,
    strip_nul,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL: Final = "https://api.coingecko.com/api/v3"
KEY_HEADER: Final = "x-cg-demo-api-key"
SERIES: Final = ("prices", "market_caps", "total_volumes")

# Demo plan: 30 calls per minute with a key; keyless use is limited harder.
PACING_WITH_KEY_SECONDS: Final = 2.5
PACING_KEYLESS_SECONDS: Final = 10.0
ATTEMPTS: Final = 3
BACKOFF_SECONDS: Final = (5.0, 15.0)
MAX_RETRY_AFTER_SECONDS: Final = 60.0
TIMEOUT_SECONDS: Final = 30.0
MAX_RESPONSE_BYTES: Final = 5 * 1024 * 1024


class CoinGeckoSource(BaseSource):
    name: ClassVar[SourceName] = SourceName.COINGECKO
    raw_table: ClassVar[str] = "coingecko_market_chart"

    def __init__(
        self,
        api_key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        sleep: Sleep = time.sleep,
        clock=time.monotonic,
    ) -> None:
        headers = {"accept": "application/json", "user-agent": "heron-dwh-ingest"}
        if api_key:
            headers[KEY_HEADER] = api_key
        self._client = httpx.Client(
            base_url=base_url,
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
        )
        self._pacing = PACING_WITH_KEY_SECONDS if api_key else PACING_KEYLESS_SECONDS
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def close(self) -> None:
        self._client.close()

    def _pace(self) -> None:
        if self._last_request is not None:
            wait = self._pacing - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    @staticmethod
    def _read_capped(response: httpx.Response) -> bytes:
        """Read the body, refusing more than MAX_RESPONSE_BYTES as it streams."""
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise SourceError(INVALID_RESPONSE)
            chunks.append(chunk)
        return b"".join(chunks)

    def _request(self, path: str, params: dict) -> tuple[int, str, bytes]:
        with self._client.stream("GET", path, params=params) as response:
            body = self._read_capped(response) if response.status_code == 200 else b""
            return response.status_code, response.headers.get("retry-after", ""), body

    def _get(self, path: str, params: dict) -> bytes:
        last_code = VENDOR_UNAVAILABLE
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(BACKOFF_SECONDS[attempt - 1])
            self._pace()
            last_attempt = attempt == ATTEMPTS - 1
            try:
                status_code, retry_after, body = self._request(path, params)
            except httpx.HTTPError as exc:
                logger.warning(
                    "coingecko request failed (%s), attempt %d", type(exc).__name__, attempt + 1
                )
                last_code = VENDOR_UNAVAILABLE
                continue
            if status_code == 429:
                last_code = RATE_LIMITED
                if retry_after.isdigit() and not last_attempt:
                    self._sleep(min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
                logger.warning("coingecko rate limited, attempt %d", attempt + 1)
                continue
            if status_code >= 500:
                last_code = VENDOR_UNAVAILABLE
                logger.warning("coingecko HTTP %d, attempt %d", status_code, attempt + 1)
                continue
            if status_code == 404:
                raise SourceError(NOT_FOUND)
            if status_code != 200:
                logger.warning("coingecko HTTP %d", status_code)
                raise SourceError(VENDOR_HTTP_ERROR)
            return body
        raise SourceError(last_code)

    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        params = {
            "vs_currency": asset.base_currency.lower(),
            "days": str(window.days),
            "interval": "daily",
        }
        # external_id is validated on input; quoting keeps it one path segment.
        body = self._get(f"/coins/{quote(asset.external_id, safe='')}/market_chart", params)
        try:
            payload = parse_json_strict(body)
        except ValueError:
            raise SourceError(INVALID_RESPONSE) from None
        if not isinstance(payload, dict):
            raise SourceError(INVALID_RESPONSE)
        payload, nul_count = strip_nul(payload)
        return RawRecord(
            asset_id=asset.asset_id,
            external_id=asset.external_id,
            request_params={**params, "days": window.days, "window": window.describe()},
            payload=payload,
            nul_stripped=nul_count,
        )

    def validate(self, record: RawRecord) -> RawRecord:
        payload = record.payload
        for series in SERIES:
            points = payload.get(series)
            if not isinstance(points, list):
                raise SourceError(INVALID_RESPONSE)
            for point in points:
                if (
                    not isinstance(point, list)
                    or len(point) != 2
                    or not is_finite_number(point[0])
                    or not (point[1] is None or is_finite_number(point[1]))
                ):
                    raise SourceError(INVALID_RESPONSE)
        if not payload["prices"]:
            raise SourceError(EMPTY_RESPONSE)
        return RawRecord(**{**record.__dict__, "points": len(payload["prices"])})
