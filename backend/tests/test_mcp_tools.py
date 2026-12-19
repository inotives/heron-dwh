"""The MCP market tools through an in-memory FastMCP client (IP-0005 T-0006).

The tools reach the warehouse only through ``mcp_app.market_service``; these
tests replace it with a service on the fake repositories of
test_market_service. The Bearer guard and the real mcp_reader engine are
covered by the integration tests.
"""

from collections.abc import AsyncIterator
from datetime import date, timedelta

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from src import mcp_app
from src.domains.market_service import MarketService
from tests.test_market_service import AAPL, BTC, FakeAssets, FakePrices, _price

LAST = date(2026, 1, 31)
ROWS = [
    *[_price(BTC, LAST - timedelta(days=i), 100 + i) for i in range(20)],
    *[_price(AAPL, LAST - timedelta(days=i), 50 + (i % 4)) for i in range(20)],
]
MARKET_TOOLS = {"list_tracked_assets", "get_price_history", "get_market_summary", "compare_assets"}


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Client]:
    monkeypatch.setattr(
        mcp_app, "market_service", lambda: MarketService(FakeAssets(), FakePrices(ROWS))
    )
    async with Client(mcp_app.mcp) as client:
        yield client


async def test_tools_are_listed_with_output_schemas_and_descriptions(client) -> None:
    tools = {tool.name: tool for tool in await client.list_tools()}
    assert set(tools) == MARKET_TOOLS | {"whoami"}
    for name in MARKET_TOOLS:
        tool = tools[name]
        assert tool.output_schema and tool.output_schema["type"] == "object", name
        assert len(tool.description or "") > 200, name
    for name in MARKET_TOOLS - {"list_tracked_assets"}:
        assert "completed UTC days" in tools[name].description, name
        assert "highest-priority source" in tools[name].description, name


async def test_list_tracked_assets(client) -> None:
    result = await client.call_tool("list_tracked_assets")
    assert [a["symbol"] for a in result.structured_content["assets"]] == ["BTC", "AAPL", "EMPTY"]
    everything = await client.call_tool("list_tracked_assets", {"include_inactive": True})
    assert "OLD" in [a["symbol"] for a in everything.structured_content["assets"]]


async def test_get_price_history(client) -> None:
    result = await client.call_tool(
        "get_price_history", {"symbol": "btc", "start_date": "2026-01-25"}
    )
    body = result.structured_content
    assert (body["symbol"], body["start_date"], body["end_date"]) == (
        "BTC",
        "2026-01-25",
        LAST.isoformat(),
    )
    assert [p["date"] for p in body["prices"]][-1] == LAST.isoformat()
    assert len(body["prices"]) == 7


async def test_get_market_summary(client) -> None:
    result = await client.call_tool("get_market_summary", {"symbols": ["btc"]})
    [row] = result.structured_content["assets"]
    assert (row["symbol"], row["return_1d"], row["days_since_last_price"]) == ("BTC", 0.1, 3)


async def test_compare_assets(client) -> None:
    result = await client.call_tool("compare_assets", {"symbols": ["BTC", "aapl"]})
    body = result.structured_content
    assert [a["symbol"] for a in body["assets"]] == ["BTC", "AAPL"]
    assert body["shared_dates"] == 20
    assert body["rebased"][0]["values"] == {"BTC": 100.0, "AAPL": 100.0}
    [corr] = body["correlations"]
    assert corr["observations"] == 19 and corr["correlation"] is not None


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("get_price_history", {"symbol": "NOPE"}, "unknown symbol: NOPE"),
        ("get_price_history", {"symbol": "OLD"}, "unknown symbol: OLD"),
        ("get_price_history", {"symbol": "BTC;DROP"}, "invalid symbol"),
        (
            "get_price_history",
            {"symbol": "BTC", "start_date": "2026-01-02", "end_date": "2026-01-01"},
            "start_date must not be after end_date",
        ),
        ("get_price_history", {"symbol": "BTC", "end_date": "0001-01-01"}, "invalid date range"),
        ("get_market_summary", {"symbols": [f"S{n}" for n in range(51)]}, "at most 50 symbols"),
        ("compare_assets", {"symbols": ["BTC"]}, "compare needs 2 to 10 distinct symbols"),
    ],
)
async def test_user_errors_are_tool_errors_with_fixed_text(
    client, tool, arguments, message
) -> None:
    with pytest.raises(ToolError) as caught:
        await client.call_tool(tool, arguments)
    assert str(caught.value) == message
    assert "DROP" not in str(caught.value)


async def test_unexpected_errors_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        async def list(self, *args):
            raise RuntimeError("connection to db host failed: test-secret-not-real")

    monkeypatch.setattr(mcp_app, "market_service", lambda: MarketService(Broken(), FakePrices([])))
    async with Client(mcp_app.mcp) as client:
        with pytest.raises(ToolError) as caught:
            await client.call_tool("list_tracked_assets")
    assert "test-secret-not-real" not in str(caught.value)
    assert "db host" not in str(caught.value)


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        (
            "get_price_history",
            {"symbol": "BTC", "start_date": "SECRETxyz"},
            "invalid arguments: start_date",
        ),
        ("get_price_history", {"symbol": 12345678}, "invalid arguments: symbol"),
        ("list_tracked_assets", {"asset_class": "SECRETxyz"}, "invalid arguments: asset_class"),
        ("get_market_summary", {"symbols": "SECRETxyz"}, "invalid arguments: symbols"),
        (
            "list_tracked_assets",
            {"SECRETkey" * 20: 1, "asset_class": "SECRETxyz"},
            "invalid arguments: asset_class, unknown argument",
        ),
        (
            "compare_assets",
            {"symbols": ["BTC", "AAPL"], "end_date": "SECRETxyz", "start_date": 5},
            "invalid arguments: end_date, start_date",
        ),
    ],
)
async def test_argument_errors_never_echo_input(client, tool, arguments, message) -> None:
    with pytest.raises(ToolError) as caught:
        await client.call_tool(tool, arguments)
    assert str(caught.value) == message
    assert "SECRET" not in str(caught.value) and "12345678" not in str(caught.value)


async def test_unexpected_tool_error_is_generic(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    """BL-0015: the client sees a fixed message; the log line is redacted."""
    secret = "test-secret-not-real-in-error"

    class Broken:
        async def list_assets(self, *args, **kwargs):
            raise RuntimeError(f"password={secret}")

    monkeypatch.setattr(mcp_app, "market_service", lambda: Broken())
    async with Client(mcp_app.mcp) as client:
        with pytest.raises(ToolError) as caught:
            await client.call_tool("list_tracked_assets")
    assert str(caught.value).startswith("internal error (correlation id ")
    assert secret not in str(caught.value)
    assert "unhandled tool error [unknown]" in caplog.text
    assert "RuntimeError" in caplog.text
    assert secret not in caplog.text
