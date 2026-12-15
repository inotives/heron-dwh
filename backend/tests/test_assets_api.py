"""Asset and mapping request models and route guards (IP-0003 T-0003).

The live endpoints are covered in tests/integration/test_assets_api.py. These
tests pin the input rules that keep vendor ids safe to put in a URL path.
"""

import pytest
from fastapi.routing import APIRoute
from pydantic import ValidationError

from src.api.v1 import assets
from src.api.v1.assets import (
    AssetCreateRequest,
    AssetUpdateRequest,
    MappingCreateRequest,
    MappingUpdateRequest,
)
from src.api.v1.common import require_data_engineer


def _asset(**overrides) -> AssetCreateRequest:
    return AssetCreateRequest(
        **{"symbol": "btc", "name": "Bitcoin", "asset_class": "crypto", **overrides}
    )


def test_asset_create_normalizes_and_defaults() -> None:
    body = _asset(symbol="  brk.b ", name="  Berkshire  ", base_currency="usd")
    assert body.symbol == "BRK.B"
    assert body.name == "Berkshire"
    assert body.base_currency == "USD"
    assert body.is_active is True
    assert body.metadata == {}


@pytest.mark.parametrize("asset_class", ["crypto", "equity", "etf", "commodity"])
def test_asset_accepts_every_asset_class(asset_class: str) -> None:
    assert _asset(asset_class=asset_class).asset_class == asset_class


def test_asset_strips_surrounding_whitespace_of_any_kind() -> None:
    assert _asset(symbol="\tbtc\n").symbol == "BTC"


@pytest.mark.parametrize(
    "overrides",
    [
        {"symbol": ""},
        {"symbol": "BT C"},
        {"symbol": "B\tC"},
        {"symbol": "-BTC"},
        {"symbol": "X" * 33},
        {"symbol": "BTC/USD"},
        {"name": "  "},
        {"name": "line\nbreak"},
        {"name": "x" * 201},
        {"asset_class": "bond"},
        {"base_currency": "US"},
        {"base_currency": "U5D"},
        {"metadata": {"blob": "x" * (16 * 1024)}},
        {"unknown": 1},
    ],
)
def test_asset_create_rejects_bad_input(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        _asset(**overrides)


@pytest.mark.parametrize("value", ["bitcoin", "BTC-USD", "^GSPC", "EURUSD=X", "usd_coin", "a.b"])
def test_external_id_accepts_vendor_forms(value: str) -> None:
    body = MappingCreateRequest(source_name="yahoo_finance", external_id=f" {value} ")
    assert body.external_id == value
    assert body.priority == 1


@pytest.mark.parametrize(
    "value",
    ["", "../bitcoin", "bit/coin", "bit coin", "bit\tcoin", "bitcoin?x=1", "bit%2Fcoin", "-x"],
)
def test_external_id_rejects_url_unsafe_values(value: str) -> None:
    with pytest.raises(ValidationError):
        MappingCreateRequest(source_name="coingecko", external_id=value)


@pytest.mark.parametrize("priority", [0, 1001])
def test_mapping_priority_bounds(priority: int) -> None:
    with pytest.raises(ValidationError):
        MappingCreateRequest(source_name="coingecko", external_id="bitcoin", priority=priority)


def test_mapping_rejects_unknown_source() -> None:
    with pytest.raises(ValidationError):
        MappingCreateRequest(source_name="binance", external_id="BTCUSDT")


@pytest.mark.parametrize("model", [AssetUpdateRequest, MappingUpdateRequest])
def test_patch_needs_a_field(model) -> None:
    with pytest.raises(ValidationError, match="no fields to update"):
        model()


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (AssetUpdateRequest, "symbol"),
        (AssetUpdateRequest, "is_active"),
        (AssetUpdateRequest, "metadata"),
        (MappingUpdateRequest, "external_id"),
        (MappingUpdateRequest, "is_active"),
    ],
)
def test_patch_refuses_null(model, field: str) -> None:
    with pytest.raises(ValidationError, match=f"{field} cannot be null"):
        model(**{field: None})


def test_patch_refuses_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        AssetUpdateRequest(id="00000000-0000-4000-8000-000000000001")
    with pytest.raises(ValidationError):
        MappingUpdateRequest(asset_id="00000000-0000-4000-8000-000000000001")


def test_mapping_patch_can_remap_and_reactivate() -> None:
    body = MappingUpdateRequest(
        source_name="coingecko", external_id="wrapped-bitcoin", is_active=True
    )
    assert body.model_fields_set == {"source_name", "external_id", "is_active"}


def test_every_route_requires_data_engineer() -> None:
    routes = [route for route in assets.router.routes if isinstance(route, APIRoute)]
    assert len(routes) == 7
    for route in routes:
        calls = {dependency.call for dependency in route.dependant.dependencies}
        assert require_data_engineer in calls, route.path
