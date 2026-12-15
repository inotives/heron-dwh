"""Stub CoinGecko server for the disposable test project (IP-0004 T-0004).

Runs as the profile-gated `stub-vendor` service on the test project's egress
network (docker/compose.test.yml). Workers reach it at
http://stub-vendor:8080 when the backend sets the test-only
COINGECKO_BASE_URL override. Standard library only.

It serves the two catalogue endpoints a coingecko run calls (IP-0004 D-o):

- ``GET /coins/list?include_platform=true``: a small fixed coin list.
- ``GET /asset_platforms``: a small fixed platform list.

Every request is answered in the current mode, which tests set through the
control port (8081, published only on a random 127.0.0.1 host port):

- ``POST /mode`` with ``{"mode": "ok"}``: valid catalogues (the default).
- ``{"mode": "error"}``: HTTP 500 (the worker retries, then fails the run).
- ``{"mode": "slow", "seconds": n}``: valid catalogues after n seconds each,
  keeping a worker running long enough to inspect it or restart the backend.
- ``GET /requests``: how many catalogue requests were served.

It also checks the request shape the connector promises: the Demo key comes in
the ``x-cg-demo-api-key`` header, never in the URL. A request with a key in the
query string, or without the header, gets HTTP 400. It never logs headers or
the key.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

VENDOR_PORT = 8080
CONTROL_PORT = 8081
COINS = [
    {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "platforms": {}},
    {"id": "ethereum", "symbol": "eth", "name": "Ethereum", "platforms": {}},
    {
        "id": "usd-coin",
        "symbol": "usdc",
        "name": "USDC",
        "platforms": {"ethereum": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "solana": ""},
    },
]
PLATFORMS = [
    {
        "id": "ethereum",
        "chain_identifier": 1,
        "name": "Ethereum",
        "shortname": "Ethereum",
        "native_coin_id": "ethereum",
    },
    {
        "id": "solana",
        "chain_identifier": None,
        "name": "Solana",
        "shortname": "",
        "native_coin_id": "solana",
    },
]
CATALOGUES = {"/coins/list": COINS, "/asset_platforms": PLATFORMS}

state_lock = threading.Lock()
state = {"mode": "ok", "seconds": 0.0, "requests": 0}


class _Base(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        # Path only: no headers, no query string.
        print(f"stub-vendor: {self.command} {urlsplit(self.path).path}", flush=True)

    def _send(self, status: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Vendor(_Base):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        catalogue = CATALOGUES.get(url.path.rstrip("/"))
        if catalogue is None:
            self._send(404, {"error": "not found"})
            return
        if any("key" in name.lower() for name in query):
            self._send(400, {"error": "api key must not be in the URL"})
            return
        if not self.headers.get("x-cg-demo-api-key"):
            self._send(400, {"error": "missing x-cg-demo-api-key header"})
            return
        if catalogue is COINS and query.get("include_platform") != ["true"]:
            self._send(400, {"error": "bad parameters"})
            return
        with state_lock:
            state["requests"] += 1
            mode, seconds = state["mode"], state["seconds"]
        if mode == "error":
            self._send(500, {"error": "stub failure"})
            return
        if mode == "slow":
            time.sleep(seconds)
        self._send(200, catalogue)


class Control(_Base):
    def do_GET(self) -> None:
        if urlsplit(self.path).path != "/requests":
            self._send(404, {"error": "not found"})
            return
        with state_lock:
            self._send(200, {"requests": state["requests"]})

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/mode":
            self._send(404, {"error": "not found"})
            return
        length = min(int(self.headers.get("Content-Length") or 0), 1024)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            mode = body["mode"]
            seconds = min(float(body.get("seconds", 0)), 300.0)
        except ValueError, KeyError, TypeError:
            self._send(400, {"error": "bad mode"})
            return
        if mode not in {"ok", "error", "slow"}:
            self._send(400, {"error": "bad mode"})
            return
        with state_lock:
            state.update(mode=mode, seconds=seconds)
        self._send(200, {"mode": mode, "seconds": seconds})


if __name__ == "__main__":
    control = ThreadingHTTPServer(("0.0.0.0", CONTROL_PORT), Control)  # noqa: S104 - test only
    threading.Thread(target=control.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", VENDOR_PORT), Vendor).serve_forever()  # noqa: S104 - test only
