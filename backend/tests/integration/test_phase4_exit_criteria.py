"""Phase 4 exit criteria on the live test stack (IP-0005 T-0007, D-f, D-o).

The backend runs as its real container. Fixed Yahoo raw rows for a crypto
and an equity asset are inserted as ingest_writer (the stub vendor serves only
CoinGecko), then a real dbt worker builds the warehouse through
`POST /api/v1/dbt/trigger`. A data_analyst then uses FastMCP's own client over
real HTTP with a PAT:

- it authenticates to /mcp, discovers every tool with an output schema, and
  gets market analytics resolved by source priority from each tool;
- without a credential /mcp answers 401;
- it has zero write permissions: no tool writes, the registry and job
  triggers answer 403, and the mcp_reader role is read-only.

The dbt job also reports source freshness (D-e) in its stored result.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from tests.integration.conftest import ComposeStack
from tests.integration.test_dbt_models import _day, _insert_yahoo
from tests.integration.test_market_repository import DAYS, _asset, _crypto_close, _equity_rows
from tests.integration.test_phase2_exit_criteria import Live
from tests.integration.test_phase3_exit_criteria import DBT_TIMEOUT, live  # noqa: F401

pytestmark = pytest.mark.integration

MARKET_TOOLS = {"list_tracked_assets", "get_price_history", "get_market_summary", "compare_assets"}


@pytest.fixture(scope="module")
def warehouse(stack: ComposeStack, live: Live) -> Iterator[dict]:  # noqa: F811
    today = datetime.now(UTC).date()
    tag = f"ITEX{uuid4().hex[:6].upper()}"
    symbols = {"crypto": f"{tag}C", "equity": f"{tag}E"}
    with stack.connect("app_writer") as conn:
        ids = {kind: _asset(conn, symbol, kind) for kind, symbol in symbols.items()}
        conn.commit()
    crypto_rows = [
        _day((today - timedelta(days=DAYS - i)).isoformat(), _crypto_close(i)) for i in range(DAYS)
    ]
    with stack.connect("ingest_writer") as conn:
        _insert_yahoo(conn, ids["crypto"], f"{symbols['crypto']}-T", crypto_rows, 30)
        _insert_yahoo(conn, ids["equity"], f"{symbols['equity']}-T", _equity_rows(), 30)
        conn.commit()
    stack.wait_jobs_idle()
    queued = live.request("POST", "/api/v1/dbt/trigger")
    assert queued.status_code == 202, queued.text
    job = live.wait(queued.json()["id"], timeout=DBT_TIMEOUT)
    analyst_jwt = live.token("data_analyst")
    created = httpx.post(
        f"{live.base_url}/api/v1/auth/tokens",
        json={"name": "it-phase4"},
        headers={"Authorization": f"Bearer {analyst_jwt}"},
        timeout=30,
    )
    assert created.status_code == 201
    try:
        yield {"symbols": symbols, "job": job, "pat": created.json()["token"], "live": live}
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.tracked_assets SET is_active = false WHERE id = ANY(%s)",
                (list(ids.values()),),
            )
            conn.commit()


def _client(live: Live, token: str) -> Client:  # noqa: F811 - not the fixture
    return Client(StreamableHttpTransport(f"{live.base_url}/mcp", auth=token))


def test_the_dbt_job_succeeds_and_reports_freshness(warehouse) -> None:
    job = warehouse["job"]
    assert job["status"] == "SUCCESS", job.get("failure_reason")
    freshness = job["result"]["freshness"]
    assert freshness["status"] == "checked"
    assert sum(freshness["counts"].values()) == 3  # the three written raw sources
    assert set(freshness["counts"]) <= {"pass", "warn"}
    assert all(item.startswith("source.heron.raw.") for item in freshness["stale"])


async def test_an_analyst_discovers_and_uses_every_tool_over_http(warehouse) -> None:
    s = warehouse["symbols"]
    async with _client(warehouse["live"], warehouse["pat"]) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == MARKET_TOOLS | {"whoami"}
        assert all(tools[name].output_schema for name in MARKET_TOOLS)

        who = (await client.call_tool("whoami")).structured_content
        assert who["role"] == "data_analyst"

        assets = (await client.call_tool("list_tracked_assets")).structured_content["assets"]
        mine = {a["symbol"]: a for a in assets if a["symbol"] in s.values()}
        assert {a["yahoo_ticker"] for a in mine.values()} == {f"{v}-T" for v in s.values()}

        history = (
            await client.call_tool("get_price_history", {"symbol": s["crypto"]})
        ).structured_content
        assert len(history["prices"]) == DAYS
        assert history["prices"][-1]["close"] == _crypto_close(DAYS - 1)
        assert {p["source_name"] for p in history["prices"]} == {"yahoo_finance"}

        summary = (
            await client.call_tool("get_market_summary", {"symbols": list(s.values())})
        ).structured_content
        rows = {row["symbol"]: row for row in summary["assets"]}
        assert rows[s["crypto"]]["last_source_name"] == "yahoo_finance"
        assert rows[s["crypto"]]["days_since_last_price"] == 1
        assert rows[s["crypto"]]["volatility_30d"] is not None
        assert rows[s["equity"]]["return_1d"] > 0  # returns use adjusted_close, not close

        comparison = (
            await client.call_tool("compare_assets", {"symbols": list(s.values())})
        ).structured_content
        assert comparison["shared_dates"] > 0
        assert comparison["correlations"][0]["correlation"] is not None


async def test_mcp_needs_a_credential(warehouse) -> None:
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            f"{warehouse['live'].base_url}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_the_analyst_has_zero_write_permissions(stack, warehouse) -> None:
    headers = {"Authorization": f"Bearer {warehouse['pat']}"}
    with httpx.Client(base_url=warehouse["live"].base_url, timeout=30) as http:
        for method, route, body in (
            ("POST", "/api/v1/assets", {"symbol": "ITX", "name": "x", "asset_class": "equity"}),
            ("POST", "/api/v1/dbt/trigger", None),
            ("POST", "/api/v1/sources/coingecko/trigger", None),
            ("GET", "/api/v1/jobs", None),
        ):
            response = http.request(method, route, json=body, headers=headers)
            assert response.status_code == 403, route
    # Every domain read runs as mcp_reader, which cannot write anything.
    with stack.connect("mcp_reader") as conn:
        for statement in (
            "DELETE FROM mart.fct_daily_prices",
            "CREATE TABLE mart.it_exit_probe (x int)",
        ):
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute(statement)
            conn.rollback()
