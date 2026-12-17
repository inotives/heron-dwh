"""`/api/v1/market/*` with real JWTs and PATs on the test database (IP-0005 T-0007).

The app runs in-process with its real lifespan (the `mcp` fixture of
test_mcp). The data is the `market` fixture of test_market_repository: fixed
Yahoo raw rows and a real `dbt build`.

- Every role reads every market route with a login JWT and with a PAT.
- No credential or a bad one gets 401; unknown or inactive symbols get 404.
- A data_analyst can read the market but cannot write the registry or queue
  a dbt build.
"""

import pytest

from tests.integration.test_market_repository import market  # noqa: F401 - fixture
from tests.integration.test_mcp import bearer, clean_users, mcp  # noqa: F401 - fixtures

pytestmark = pytest.mark.integration

ROLES = ("super_admin", "data_engineer", "data_analyst")


def _routes(symbols: dict[str, str]) -> list[tuple[str, dict]]:
    crypto = symbols["crypto"]
    return [
        ("/api/v1/market/assets", {}),
        (f"/api/v1/market/assets/{crypto}", {}),
        (f"/api/v1/market/prices/{crypto.lower()}", {}),
        ("/api/v1/market/summary", {"symbols": [crypto, symbols["equity"]]}),
    ]


@pytest.mark.parametrize("role", ROLES)
async def test_every_role_reads_with_jwt_and_pat(mcp, market, role) -> None:  # noqa: F811
    jwt_token = await mcp.seed_jwt(role)
    pat = (await mcp.create_pat(jwt_token))["token"]
    for token in (jwt_token, pat):
        for route, params in _routes(market["symbols"]):
            response = await mcp.client.get(route, params=params, headers=bearer(token))
            assert response.status_code == 200, (role, route, response.status_code)
    summary = await mcp.client.get(
        "/api/v1/market/summary",
        params={"symbols": [market["symbols"]["crypto"]]},
        headers=bearer(pat),
    )
    [row] = summary.json()["assets"]
    assert (row["symbol"], row["days_since_last_price"]) == (market["symbols"]["crypto"], 1)


async def test_credentials_and_symbols_are_checked(mcp, market) -> None:  # noqa: F811
    for headers in ({}, bearer("not-a-token"), bearer("heron_pat_" + "x" * 43)):
        response = await mcp.client.get("/api/v1/market/assets", headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
    token = await mcp.seed_jwt("data_analyst")
    for route in (
        "/api/v1/market/prices/NO-SUCH-SYMBOL",
        f"/api/v1/market/prices/{market['symbols']['inactive']}",
        "/api/v1/market/assets/NO-SUCH-SYMBOL",
    ):
        response = await mcp.client.get(route, headers=bearer(token))
        assert response.status_code == 404, route
    response = await mcp.client.get(
        f"/api/v1/market/prices/{market['symbols']['crypto']}",
        params={"start_date": "2020-01-01", "end_date": "2026-01-01"},
        headers=bearer(token),
    )
    assert response.status_code == 422


async def test_an_analyst_cannot_write(mcp, market) -> None:  # noqa: F811
    token = await mcp.seed_jwt("data_analyst")
    writes = [
        ("POST", "/api/v1/assets", {"symbol": "ITW", "name": "x", "asset_class": "equity"}),
        ("POST", "/api/v1/dbt/trigger", None),
        ("POST", "/api/v1/sources/yahoo_finance/trigger", None),
    ]
    for method, route, body in writes:
        response = await mcp.client.request(method, route, json=body, headers=bearer(token))
        assert response.status_code == 403, route


async def test_mcp_tools_read_the_warehouse_in_process(mcp, market) -> None:  # noqa: F811
    """The tools find the mcp_reader engine through the /mcp route, not a fake."""
    pat = (await mcp.create_pat(await mcp.seed_jwt("data_analyst")))["token"]
    async with mcp.mcp_client(pat) as client:
        result = await client.call_tool(
            "get_market_summary", {"symbols": [market["symbols"]["crypto"]]}
        )
    [row] = result.structured_content["assets"]
    assert row["symbol"] == market["symbols"]["crypto"]
