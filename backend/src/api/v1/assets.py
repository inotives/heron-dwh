"""Tracked asset and vendor mapping registry for ``data_engineer``+ (spec 5.3, D3).

All reads and writes use the ``app_writer`` pool (D8). Writes accept a login
JWT or a PAT: D24 limits only credential management and user-admin writes.

There is no delete. ``is_active = false`` retires an asset or a mapping,
because raw rows keep their ids and Phase 3 history needs them. ``PATCH`` can
change a mapping's ``source_name`` and ``external_id`` and can reactivate a
row, so an engineer can remap an asset or reuse a vendor id.

Input rules (the database enforces the same shape with ``CHECK``s):
- ``symbol`` is stripped and upper-cased: letters, digits, ``.`` and ``-``.
- ``external_id`` is stripped and limited to the characters vendor ids use.
  The CoinGecko connector puts it in a URL path, so ``/``, ``?``, ``%`` and
  whitespace are refused.
- ``name`` is stripped; control characters are refused.
"""

import json
import logging
import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from src.api.v1.common import AppWriter, not_found, require_data_engineer
from src.sources import SourceName

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1",
    tags=["assets"],
    dependencies=[Depends(require_data_engineer)],
)

SYMBOL_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,31}")
EXTERNAL_ID_PATTERN = re.compile(r"[A-Za-z0-9^][A-Za-z0-9._\-^=]{0,127}")
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
MAX_METADATA_BYTES = 16 * 1024


class AssetClass(StrEnum):
    CRYPTO = "crypto"
    EQUITY = "equity"
    ETF = "etf"
    COMMODITY = "commodity"


def _symbol(value: str) -> str:
    value = value.strip().upper()
    if not SYMBOL_PATTERN.fullmatch(value):
        raise ValueError("symbol must be 1-32 letters, digits, '.' or '-'")
    return value


def _external_id(value: str) -> str:
    value = value.strip()
    if not EXTERNAL_ID_PATTERN.fullmatch(value):
        raise ValueError("external_id must be 1-128 letters, digits or . _ - ^ =")
    return value


def _name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 200 or any(not ch.isprintable() for ch in value):
        raise ValueError("name must be 1-200 printable characters")
    return value


def _currency(value: str) -> str:
    value = value.strip().upper()
    if not CURRENCY_PATTERN.fullmatch(value):
        raise ValueError("base_currency must be a 3-letter currency code")
    return value


def _metadata(value: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(value).encode()) > MAX_METADATA_BYTES:
        raise ValueError(f"metadata must be at most {MAX_METADATA_BYTES} bytes as JSON")
    return value


Symbol = Annotated[str, Field(max_length=64), AfterValidator(_symbol)]
ExternalId = Annotated[str, Field(max_length=256), AfterValidator(_external_id)]
AssetName = Annotated[str, Field(max_length=400), AfterValidator(_name)]
Currency = Annotated[str, Field(max_length=8), AfterValidator(_currency)]
Metadata = Annotated[dict[str, Any], AfterValidator(_metadata)]
Priority = Annotated[int, Field(ge=1, le=1000)]


class MappingResponse(BaseModel):
    id: UUID
    asset_id: UUID
    source_name: SourceName
    external_id: str
    priority: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AssetResponse(BaseModel):
    id: UUID
    symbol: str
    name: str
    asset_class: AssetClass
    base_currency: str
    is_active: bool
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    mappings: list[MappingResponse]


class AssetCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: Symbol
    name: AssetName
    asset_class: AssetClass
    base_currency: Currency = "USD"
    is_active: bool = True
    metadata: Metadata = Field(default_factory=dict)


class _PatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("no fields to update")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class AssetUpdateRequest(_PatchRequest):
    symbol: Symbol | None = None
    name: AssetName | None = None
    asset_class: AssetClass | None = None
    base_currency: Currency | None = None
    is_active: bool | None = None
    metadata: Metadata | None = None


class MappingCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_name: SourceName
    external_id: ExternalId
    priority: Priority = 1
    is_active: bool = True


class MappingUpdateRequest(_PatchRequest):
    source_name: SourceName | None = None
    external_id: ExternalId | None = None
    priority: Priority | None = None
    is_active: bool | None = None


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)


ASSET_CONFLICT = "an asset with this symbol already exists"
MAPPING_CONFLICT = (
    "mapping conflicts with an existing one: an asset has one mapping per source,"
    " and a vendor id maps to one asset"
)

ASSET_COLUMNS = (
    "id, symbol, name, asset_class, base_currency, is_active, metadata, created_at, updated_at"
)
MAPPING_COLUMNS = (
    "id, asset_id, source_name, external_id, priority, is_active, created_at, updated_at"
)


async def _mappings(conn: AsyncConnection, asset_ids: list[UUID]) -> dict[UUID, list]:
    rows = await conn.execute(
        text(
            f"SELECT {MAPPING_COLUMNS} FROM config.asset_source_mappings"  # noqa: S608
            " WHERE asset_id = ANY(:ids) ORDER BY priority, source_name"
        ),
        {"ids": asset_ids},
    )
    grouped: dict[UUID, list] = {asset_id: [] for asset_id in asset_ids}
    for row in rows:
        grouped[row.asset_id].append(MappingResponse(**row._asdict()))
    return grouped


async def _asset(conn: AsyncConnection, asset_id: UUID) -> AssetResponse:
    row = (
        await conn.execute(
            text(f"SELECT {ASSET_COLUMNS} FROM config.tracked_assets WHERE id = :id"),  # noqa: S608
            {"id": asset_id},
        )
    ).one_or_none()
    if row is None:
        raise not_found()
    mappings = await _mappings(conn, [asset_id])
    return AssetResponse(**row._asdict(), mappings=mappings[asset_id])


def _set_clause(fields: dict[str, Any], casts: dict[str, str] | None = None) -> str:
    # Column names come from the request model's own field names, never input.
    casts = casts or {}
    parts = [
        f"{name} = CAST(:{name} AS {casts[name]})" if name in casts else f"{name} = :{name}"
        for name in fields
    ]
    return ", ".join([*parts, "updated_at = now()"])


@router.get("/assets")
async def list_assets(engine: AppWriter) -> list[AssetResponse]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(f"SELECT {ASSET_COLUMNS} FROM config.tracked_assets ORDER BY symbol")  # noqa: S608
            )
        ).all()
        mappings = await _mappings(conn, [row.id for row in rows])
    return [AssetResponse(**row._asdict(), mappings=mappings[row.id]) for row in rows]


@router.post(
    "/assets",
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "Symbol already exists"}},
)
async def create_asset(body: AssetCreateRequest, engine: AppWriter) -> AssetResponse:
    try:
        async with engine.begin() as conn:
            asset_id = await conn.scalar(
                text(
                    "INSERT INTO config.tracked_assets"
                    " (symbol, name, asset_class, base_currency, is_active, metadata)"
                    " VALUES (:symbol, :name, :asset_class, :base_currency, :is_active,"
                    " CAST(:metadata AS jsonb)) RETURNING id"
                ),
                {
                    **body.model_dump(mode="json", exclude={"metadata"}),
                    "metadata": json.dumps(body.metadata),
                },
            )
            asset = await _asset(conn, asset_id)
    except IntegrityError:
        raise _conflict(ASSET_CONFLICT) from None
    logger.info("asset created: %s (%s)", asset.id, asset.symbol)
    return asset


@router.get("/assets/{asset_id}", responses={404: {"description": "No such asset"}})
async def get_asset(asset_id: UUID, engine: AppWriter) -> AssetResponse:
    async with engine.connect() as conn:
        return await _asset(conn, asset_id)


@router.patch(
    "/assets/{asset_id}",
    responses={404: {"description": "No such asset"}, 409: {"description": "Symbol exists"}},
)
async def update_asset(
    asset_id: UUID, body: AssetUpdateRequest, engine: AppWriter
) -> AssetResponse:
    fields = body.model_dump(mode="json", include=body.model_fields_set)
    if "metadata" in fields:
        fields["metadata"] = json.dumps(fields["metadata"])
    try:
        async with engine.begin() as conn:
            updated = await conn.scalar(
                text(
                    "UPDATE config.tracked_assets"  # noqa: S608 - fixed column names
                    f" SET {_set_clause(fields, {'metadata': 'jsonb'})}"
                    " WHERE id = :asset_id RETURNING id"
                ),
                {**fields, "asset_id": asset_id},
            )
            if updated is None:
                raise not_found()
            asset = await _asset(conn, asset_id)
    except IntegrityError:
        raise _conflict(ASSET_CONFLICT) from None
    logger.info("asset updated: %s (fields: %s)", asset_id, ",".join(sorted(fields)))
    return asset


@router.get("/assets/{asset_id}/mappings", responses={404: {"description": "No such asset"}})
async def list_asset_mappings(asset_id: UUID, engine: AppWriter) -> list[MappingResponse]:
    async with engine.connect() as conn:
        return (await _asset(conn, asset_id)).mappings


@router.post(
    "/assets/{asset_id}/mappings",
    status_code=status.HTTP_201_CREATED,
    responses={404: {"description": "No such asset"}, 409: {"description": "Mapping conflict"}},
)
async def create_mapping(
    asset_id: UUID, body: MappingCreateRequest, engine: AppWriter
) -> MappingResponse:
    try:
        async with engine.begin() as conn:
            # Lock the asset row so it cannot vanish between the check and the insert.
            exists = await conn.scalar(
                text("SELECT 1 FROM config.tracked_assets WHERE id = :id FOR SHARE"),
                {"id": asset_id},
            )
            if exists is None:
                raise not_found()
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO config.asset_source_mappings"  # noqa: S608
                        " (asset_id, source_name, external_id, priority, is_active)"
                        " VALUES (:asset_id, :source_name, :external_id, :priority, :is_active)"
                        f" RETURNING {MAPPING_COLUMNS}"
                    ),
                    {**body.model_dump(mode="json"), "asset_id": asset_id},
                )
            ).one()
    except IntegrityError:
        raise _conflict(MAPPING_CONFLICT) from None
    logger.info("mapping created: %s (asset %s, %s)", row.id, asset_id, body.source_name.value)
    return MappingResponse(**row._asdict())


@router.patch(
    "/mappings/{mapping_id}",
    responses={404: {"description": "No such mapping"}, 409: {"description": "Mapping conflict"}},
)
async def update_mapping(
    mapping_id: UUID, body: MappingUpdateRequest, engine: AppWriter
) -> MappingResponse:
    fields = body.model_dump(mode="json", include=body.model_fields_set)
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "UPDATE config.asset_source_mappings"  # noqa: S608 - fixed column names
                        f" SET {_set_clause(fields)}"
                        f" WHERE id = :mapping_id RETURNING {MAPPING_COLUMNS}"
                    ),
                    {**fields, "mapping_id": mapping_id},
                )
            ).one_or_none()
    except IntegrityError:
        raise _conflict(MAPPING_CONFLICT) from None
    if row is None:
        raise not_found()
    logger.info("mapping updated: %s (fields: %s)", mapping_id, ",".join(sorted(fields)))
    return MappingResponse(**row._asdict())
