"""Asset and mapping endpoints against the real test database (IP-0003 T-0003).

The app runs in-process with its real lifespan (the `api` fixture from
test_auth_api). Assets made here use symbols starting with `IT-` and are
removed at module end, together with their mappings.
"""

from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest

from tests.integration.conftest import ComposeStack
from tests.integration.test_auth_api import Api, bearer, open_api

pytestmark = pytest.mark.integration

MISSING = "00000000-0000-4000-8000-00000000dead"


@pytest.fixture
async def api(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    async with open_api(stack, monkeypatch) as opened:
        yield opened


def _symbol() -> str:
    return f"IT-{uuid4().hex[:8].upper()}"


@pytest.fixture(scope="module", autouse=True)
def clean_assets(stack: ComposeStack) -> Iterator[None]:
    yield
    with stack.connect("app_writer", autocommit=True) as conn:
        conn.execute(
            "DELETE FROM config.asset_source_mappings WHERE asset_id IN "
            "(SELECT id FROM config.tracked_assets WHERE symbol LIKE 'IT-%')"
        )
        conn.execute("DELETE FROM config.tracked_assets WHERE symbol LIKE 'IT-%'")


async def _create(api: Api, headers: dict[str, str], **body) -> dict:
    response = await api.client.post(
        "/api/v1/assets",
        json={"symbol": _symbol(), "name": "Probe asset", "asset_class": "crypto", **body},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _map(api: Api, headers: dict[str, str], asset_id: str, **body):
    return await api.client.post(
        f"/api/v1/assets/{asset_id}/mappings",
        json={"source_name": "coingecko", "external_id": f"it-{uuid4().hex[:8]}", **body},
        headers=headers,
    )


async def test_list_shows_the_starter_seed(api: Api) -> None:
    response = await api.client.get(
        "/api/v1/assets", headers=await api.seed_headers("data_engineer")
    )
    assert response.status_code == 200
    by_symbol = {asset["symbol"]: asset for asset in response.json()}
    assert {"BTC", "ETH", "AAPL", "SPY"} <= set(by_symbol)
    btc = by_symbol["BTC"]
    assert btc["asset_class"] == "crypto"
    assert [(m["source_name"], m["external_id"], m["priority"]) for m in btc["mappings"]] == [
        ("coingecko", "bitcoin", 1),
        ("yahoo_finance", "BTC-USD", 2),
    ]


@pytest.mark.parametrize("role", ["data_engineer", "super_admin"])
async def test_asset_lifecycle(api: Api, role: str) -> None:
    headers = await api.seed_headers(role)
    created = await _create(api, headers, symbol=" it-abc ", base_currency="usd")
    asset_id = created["id"]
    assert created["symbol"] == "IT-ABC"
    assert created["base_currency"] == "USD"
    assert created["is_active"] is True
    assert created["mappings"] == []

    patched = await api.client.patch(
        f"/api/v1/assets/{asset_id}",
        json={"name": "Renamed", "metadata": {"note": "x"}},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Renamed"
    assert patched.json()["metadata"] == {"note": "x"}
    assert patched.json()["updated_at"] >= created["updated_at"]

    for active in (False, True):
        toggled = await api.client.patch(
            f"/api/v1/assets/{asset_id}", json={"is_active": active}, headers=headers
        )
        assert toggled.status_code == 200
        assert toggled.json()["is_active"] is active

    fetched = await api.client.get(f"/api/v1/assets/{asset_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Renamed"
    # Clean up the fixed symbol so the other parametrized run can reuse it.
    await api.client.patch(
        f"/api/v1/assets/{asset_id}", json={"symbol": _symbol()}, headers=headers
    )


async def test_asset_conflicts_and_not_found(api: Api) -> None:
    headers = await api.seed_headers("data_engineer")
    duplicate = await api.client.post(
        "/api/v1/assets",
        json={"symbol": "btc", "name": "Dup", "asset_class": "crypto"},
        headers=headers,
    )
    assert duplicate.status_code == 409
    created = await _create(api, headers)
    rename = await api.client.patch(
        f"/api/v1/assets/{created['id']}", json={"symbol": "ETH"}, headers=headers
    )
    assert rename.status_code == 409
    assert (await api.client.get(f"/api/v1/assets/{MISSING}", headers=headers)).status_code == 404
    missing_patch = await api.client.patch(
        f"/api/v1/assets/{MISSING}", json={"name": "x"}, headers=headers
    )
    assert missing_patch.status_code == 404
    assert (
        await api.client.get(f"/api/v1/assets/{MISSING}/mappings", headers=headers)
    ).status_code == 404
    bad = await api.client.post(
        "/api/v1/assets",
        json={"symbol": "BAD/SYM", "name": "x", "asset_class": "crypto"},
        headers=headers,
    )
    assert bad.status_code == 422
    assert "BAD/SYM" not in bad.text  # 422 bodies never echo input


async def test_mapping_lifecycle_and_conflicts(api: Api) -> None:
    headers = await api.seed_headers("data_engineer")
    asset = await _create(api, headers)
    other = await _create(api, headers)

    created = await _map(api, headers, asset["id"], external_id="it-coin-a")
    assert created.status_code == 201
    mapping = created.json()
    assert mapping["asset_id"] == asset["id"]
    assert mapping["priority"] == 1

    # One mapping per asset and source; one asset per vendor id.
    assert (await _map(api, headers, asset["id"])).status_code == 409
    assert (await _map(api, headers, other["id"], external_id="it-coin-a")).status_code == 409
    assert (await _map(api, headers, other["id"], external_id="bitcoin")).status_code == 409
    assert (await _map(api, headers, MISSING)).status_code == 404

    # A retired mapping still holds its vendor id; remapping frees it.
    retired = await api.client.patch(
        f"/api/v1/mappings/{mapping['id']}",
        json={"is_active": False, "external_id": "it-coin-b", "priority": 3},
        headers=headers,
    )
    assert retired.status_code == 200
    assert retired.json()["is_active"] is False
    assert retired.json()["external_id"] == "it-coin-b"
    assert retired.json()["priority"] == 3
    reused = await _map(api, headers, other["id"], external_id="it-coin-a")
    assert reused.status_code == 201

    moved = await api.client.patch(
        f"/api/v1/mappings/{mapping['id']}",
        json={"source_name": "yahoo_finance", "external_id": "IT-A-USD", "is_active": True},
        headers=headers,
    )
    assert moved.status_code == 200
    assert moved.json()["source_name"] == "yahoo_finance"

    listed = await api.client.get(f"/api/v1/assets/{asset['id']}/mappings", headers=headers)
    assert [m["external_id"] for m in listed.json()] == ["IT-A-USD"]
    clash = await api.client.patch(
        f"/api/v1/mappings/{mapping['id']}", json={"external_id": "AAPL"}, headers=headers
    )
    assert clash.status_code == 409
    missing = await api.client.patch(
        f"/api/v1/mappings/{MISSING}", json={"priority": 2}, headers=headers
    )
    assert missing.status_code == 404


async def test_a_pat_can_write(api: Api) -> None:
    jwt = await api.seed_headers("data_engineer")
    pat = bearer((await api.create_pat(jwt, name="it-assets"))["token"])
    asset = await _create(api, pat)
    assert (await _map(api, pat, asset["id"])).status_code == 201


async def test_data_analyst_and_anonymous_are_refused(api: Api) -> None:
    analyst = await api.seed_headers("data_analyst")
    calls = [
        ("GET", "/api/v1/assets", None),
        ("POST", "/api/v1/assets", {"symbol": _symbol(), "name": "x", "asset_class": "crypto"}),
        ("GET", f"/api/v1/assets/{MISSING}", None),
        ("PATCH", f"/api/v1/assets/{MISSING}", {"name": "x"}),
        ("GET", f"/api/v1/assets/{MISSING}/mappings", None),
        ("POST", f"/api/v1/assets/{MISSING}/mappings", {"source_name": "coingecko"}),
        ("PATCH", f"/api/v1/mappings/{MISSING}", {"priority": 2}),
    ]
    for method, path, body in calls:
        forbidden = await api.client.request(method, path, json=body, headers=analyst)
        assert forbidden.status_code == 403, (method, path)
        anonymous = await api.client.request(method, path, json=body)
        assert anonymous.status_code == 401, (method, path)
    with api.stack.connect("app_writer", autocommit=True) as conn:
        made = conn.execute(
            "SELECT count(*) FROM config.tracked_assets WHERE name = 'x'"
        ).fetchone()
    assert made == (0,)
