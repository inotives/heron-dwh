"""REST market endpoints: roles, errors and contract (IP-0005 T-0005).

The service runs on the fake repositories of test_market_service; the role
check runs on an overridden current user. Real JWTs and PATs on the live stack
are covered by tests/integration/test_market_api.py.
"""

from collections.abc import AsyncIterator
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from src.api.v1.common import get_market_service
from src.core.auth import AuthMethod, CurrentUser, Role, get_auth_store, get_current_user
from src.core.login_limiter import LoginLimiter
from src.domains.market_service import MarketService
from src.main import app
from tests.test_market_service import BTC, FakeAssets, FakePrices, _price

LAST = date(2026, 1, 31)
ROWS = [_price(BTC, LAST - timedelta(days=i), 100 + i) for i in range(10)]
ROUTES = (
    "/api/v1/market/assets",
    "/api/v1/market/assets/BTC",
    "/api/v1/market/prices/BTC",
    "/api/v1/market/summary",
)


def _user(role: Role, method: AuthMethod) -> CurrentUser:
    return CurrentUser(
        id=UUID(int=9),
        email="analyst@example.test",
        display_name=None,
        role=role,
        auth_method=method,
        token_id=UUID(int=8) if method is AuthMethod.PAT else None,
    )


@pytest.fixture
async def client() -> AsyncIterator[tuple[httpx.AsyncClient, dict]]:
    state = {"user": _user(Role.DATA_ANALYST, AuthMethod.PAT)}
    app.dependency_overrides[get_market_service] = lambda: MarketService(
        FakeAssets(), FakePrices(ROWS)
    )
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    app.state.login_limiter = LoginLimiter()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http, state
    app.dependency_overrides.clear()
    del app.state.login_limiter


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("method", [AuthMethod.JWT, AuthMethod.PAT])
async def test_every_role_reads_with_jwt_and_pat(client, role, method) -> None:
    http, state = client
    state["user"] = _user(role, method)
    for route in ROUTES:
        response = await http.get(route)
        assert response.status_code == 200, (route, response.text)


async def test_bodies_follow_the_models(client) -> None:
    http, _ = client
    assets = (await http.get("/api/v1/market/assets")).json()["assets"]
    assert [a["symbol"] for a in assets] == ["BTC", "AAPL", "EMPTY"]
    inactive = await http.get("/api/v1/market/assets", params={"include_inactive": "true"})
    assert "OLD" in [a["symbol"] for a in inactive.json()["assets"]]
    assert (await http.get("/api/v1/market/assets/old")).json()["is_active"] is False
    prices = (await http.get("/api/v1/market/prices/btc")).json()
    assert (prices["symbol"], prices["end_date"]) == ("BTC", LAST.isoformat())
    assert prices["prices"][-1] == {
        "date": LAST.isoformat(),
        "open": None,
        "high": 1.5,
        "low": None,
        "close": 100.0,
        "adj_close": None,
        "adjusted_close": 100.0,
        "volume": 10.0,
        "source_name": "yahoo_finance",
        "source_count": 1,
    }
    summary = await http.get("/api/v1/market/summary", params=[("symbols", "btc")])
    assert summary.json()["assets"][0]["days_since_last_price"] == 3


async def test_unknown_and_inactive_symbols_get_404(client) -> None:
    http, _ = client
    for route in (
        "/api/v1/market/assets/NOPE",
        "/api/v1/market/prices/NOPE",
        "/api/v1/market/prices/OLD",  # inactive: no prices
    ):
        response = await http.get(route)
        assert (response.status_code, response.json()) == (404, {"detail": "not found"}), route
    response = await http.get("/api/v1/market/summary", params=[("symbols", "OLD")])
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("route", "params", "where"),
    [
        (
            "/api/v1/market/prices/BTC",
            {"start_date": "2026-01-02", "end_date": "2026-01-01"},
            "query",
        ),
        (
            "/api/v1/market/prices/BTC",
            {"start_date": "2010-01-01", "end_date": "2026-01-01"},
            "query",
        ),
        ("/api/v1/market/prices/BTC", {"end_date": "0001-01-01"}, "query"),
        ("/api/v1/market/assets/BTC%3BDROP", {}, "path"),
        ("/api/v1/market/prices/BTC%3BDROP", {}, "path"),
        ("/api/v1/market/summary", [("symbols", f"S{n}") for n in range(51)], "query"),
    ],
)
async def test_bad_input_gets_422_without_echo(client, route, params, where) -> None:
    http, _ = client
    response = await http.get(route, params=params)
    assert response.status_code == 422, response.text
    [error] = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"} and error["loc"] == [where]
    assert "DROP" not in response.text


async def test_framework_validation_gets_422(client) -> None:
    http, _ = client
    for params in ({"asset_class": "stock"}, {"start_date": "yesterday"}):
        route = "/api/v1/market/prices/BTC" if "start_date" in params else "/api/v1/market/assets"
        response = await http.get(route, params=params)
        assert response.status_code == 422, params
    response = await http.get("/api/v1/market/assets/" + "A" * 65)
    assert response.status_code == 422


async def test_no_credential_gets_401() -> None:
    app.dependency_overrides[get_auth_store] = lambda: None
    app.state.settings = SimpleNamespace()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            for route in ROUTES:
                response = await http.get(route)
                assert response.status_code == 401, route
                assert response.headers["www-authenticate"] == "Bearer"
    finally:
        app.dependency_overrides.clear()
        del app.state.settings


def test_openapi_lists_the_market_routes_with_models() -> None:
    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/market/assets": "AssetList",
        "/api/v1/market/assets/{symbol}": "MarketAsset",
        "/api/v1/market/prices/{symbol}": "PriceHistory",
        "/api/v1/market/summary": "MarketSummaryList",
    }
    for path, model in expected.items():
        operation = paths[path]["get"]
        schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"].endswith(f"/{model}"), path
        assert set(paths[path]) == {"get"}, path
    for path in ("/api/v1/market/prices/{symbol}", "/api/v1/market/summary"):
        assert "404" in paths[path]["get"]["responses"]
