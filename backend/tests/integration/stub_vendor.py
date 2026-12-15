"""Stub CoinGecko server for the disposable test project (IP-0003 T-0007).

Runs as the profile-gated `stub-vendor` service on the test project's egress
network (docker/compose.test.yml). Workers reach it at
http://stub-vendor:8080 when the backend sets the test-only
COINGECKO_BASE_URL override. Standard library only.

It serves ``GET /coins/{id}/market_chart?vs_currency=..&days=N&interval=daily``.
The mode comes from the coin id, so one stub serves every test at once:

- ``stub-error*``: HTTP 500 (the worker retries, then fails the run).
- ``stub-slow-<n>``: answers normally after n seconds (``stub-slow`` alone
  waits ``STUB_SLOW_SECONDS``), keeping a worker running long enough to
  inspect it or restart the backend.
- anything else: a valid daily series of N+1 points.

It also checks the request shape the connector promises: the Demo key comes in
the ``x-cg-demo-api-key`` header, never in the URL. A request with a key in the
query string, or without the header, gets HTTP 400. It never logs headers or
the key.
"""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

PORT = 8080
SLOW_SECONDS = float(os.environ.get("STUB_SLOW_SECONDS", "20"))
DAY_MS = 86_400_000
START_MS = 1_765_670_400_000  # 2025-12-14T00:00:00Z


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        # Path only: no headers, no query string.
        print(f"stub-vendor: {self.command} {urlsplit(self.path).path}", flush=True)

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        parts = url.path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "coins" or parts[2] != "market_chart":
            self._send(404, {"error": "not found"})
            return
        if any("key" in name.lower() for name in query):
            self._send(400, {"error": "api key must not be in the URL"})
            return
        if not self.headers.get("x-cg-demo-api-key"):
            self._send(400, {"error": "missing x-cg-demo-api-key header"})
            return
        if query.get("interval") != ["daily"] or not query.get("vs_currency"):
            self._send(400, {"error": "bad parameters"})
            return
        coin = unquote(parts[1])
        if coin.startswith("stub-error"):
            self._send(500, {"error": "stub failure"})
            return
        if coin.startswith("stub-slow"):
            suffix = coin.removeprefix("stub-slow").lstrip("-").split("-")[0]
            time.sleep(min(float(suffix), 120.0) if suffix.isdigit() else SLOW_SECONDS)
        days = int(query.get("days", ["30"])[0])
        stamps = [START_MS + n * DAY_MS for n in range(days + 1)]
        self._send(
            200,
            {
                "prices": [[t, 100.0 + n] for n, t in enumerate(stamps)],
                "market_caps": [[t, 1.0e9 + n] for n, t in enumerate(stamps)],
                "total_volumes": [[t, 5.0e6 + n] for n, t in enumerate(stamps)],
            },
        )


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104 - test network only
