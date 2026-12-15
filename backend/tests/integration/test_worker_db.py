"""The worker's database access as `ingest_writer` (IP-0003 T-0004).

Runs the worker's Repository, run_ingest() and run_catalogues() against the
real test database, with fake vendors: active mappings are read through
ingest_writer's SELECT on config (inactive assets and mappings skipped), rows
land in raw with the run's batch_id, and a failed load writes nothing (one
transaction). Rows are tagged with fresh batch ids; raw is append-only, so the
session teardown (`down -v`) removes them.
"""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.sources import SourceName
from src.sources.base import (
    AssetTarget,
    BaseSource,
    CatalogueRecord,
    CatalogueSource,
    FetchWindow,
    RawRecord,
)
from src.worker import Repository, WorkerSettings, run_catalogues, run_ingest
from tests.integration.conftest import DB_NAME, ComposeStack

pytestmark = pytest.mark.integration


class StubSource(BaseSource):
    name = SourceName.YAHOO_FINANCE
    raw_table = "yahoo_finance_ohlcv"

    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        return RawRecord(asset.asset_id, asset.external_id, window.describe(), {"prices": [[1, 2]]})

    def validate(self, record: RawRecord) -> RawRecord:
        return record


class StubCatalogues(CatalogueSource):
    name = SourceName.COINGECKO
    raw_tables = ("coingecko_coins", "coingecko_asset_platforms")

    def fetch_catalogues(self) -> list[CatalogueRecord]:
        return [
            CatalogueRecord(self.raw_tables[0], {"path": "/coins/list"}, [{"id": "c"}]),
            CatalogueRecord(self.raw_tables[1], {"path": "/asset_platforms"}, [{"id": "p"}]),
        ]

    def validate_catalogue(self, record: CatalogueRecord) -> CatalogueRecord:
        return record


@pytest.fixture
async def engine(stack: ComposeStack) -> AsyncIterator[AsyncEngine]:
    url = URL.create(
        "postgresql+asyncpg",
        username="ingest_writer",
        password=stack.passwords["ingest_writer"],
        host=stack.host,
        port=stack.port,
        database=DB_NAME,
    )
    created = create_async_engine(url, hide_parameters=True, connect_args={"ssl": False})
    try:
        yield created
    finally:
        await created.dispose()


def _settings(
    stack: ComposeStack, batch_id: UUID, source: SourceName = SourceName.YAHOO_FINANCE
) -> WorkerSettings:
    return WorkerSettings(
        db_host=stack.host,
        db_port=stack.port,
        db_name=DB_NAME,
        ingest_writer_password=stack.passwords["ingest_writer"],
        heron_job_run_id=batch_id,
        heron_source=source,
        heron_lookback_days=7,
    )


def _rows(stack: ComposeStack, batch_id: UUID) -> list[tuple]:
    with stack.connect("ingest_writer") as conn:
        return conn.execute(
            "SELECT external_id, request_params->>'days', payload "
            "FROM raw.yahoo_finance_ohlcv WHERE batch_id = %s ORDER BY external_id",
            (batch_id,),
        ).fetchall()


async def test_reads_active_mappings(engine) -> None:
    targets = await Repository(engine).active_targets(SourceName.COINGECKO)
    assert {(t.symbol, t.external_id, t.base_currency) for t in targets} >= {
        ("BTC", "bitcoin", "USD"),
        ("ETH", "ethereum", "USD"),
    }
    yahoo = await Repository(engine).active_targets(SourceName.YAHOO_FINANCE)
    assert {t.external_id for t in yahoo} >= {"BTC-USD", "ETH-USD", "AAPL", "SPY"}


async def test_inactive_assets_and_mappings_are_skipped(stack, engine) -> None:
    tag = uuid4().hex[:8].upper()
    ids = []
    with stack.connect("app_writer") as conn:
        for asset_active, mapping_active in ((True, False), (False, True)):
            asset_id = conn.execute(
                "INSERT INTO config.tracked_assets (symbol, name, asset_class, is_active)"
                " VALUES (%s, 'Probe', 'equity', %s) RETURNING id",
                (f"IT{tag}{len(ids)}", asset_active),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO config.asset_source_mappings"
                " (asset_id, source_name, external_id, is_active)"
                " VALUES (%s, 'yahoo_finance', %s, %s)",
                (asset_id, f"IT{tag}{len(ids)}", mapping_active),
            )
            ids.append(asset_id)
        conn.commit()
    try:
        targets = await Repository(engine).active_targets(SourceName.YAHOO_FINANCE)
        assert not {t.asset_id for t in targets} & set(ids)
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = false"
                " WHERE asset_id = ANY(%s)",
                (ids,),
            )
            conn.execute(
                "UPDATE config.tracked_assets SET is_active = false WHERE id = ANY(%s)", (ids,)
            )
            conn.commit()


async def test_run_writes_one_row_per_asset_with_the_batch_id(stack, engine) -> None:
    batch_id = uuid4()
    result = await run_ingest(_settings(stack, batch_id), Repository(engine), StubSource())
    assert result.status == "success"
    rows = _rows(stack, batch_id)
    assert len(rows) == result.rows_written >= 2
    assert {row[0] for row in rows} >= {"BTC-USD", "AAPL"}
    assert {row[1] for row in rows} == {"7"}
    assert rows[0][2] == {"prices": [[1, 2]]}


async def test_failed_load_writes_nothing(stack, engine) -> None:
    batch_id = uuid4()
    asset = uuid4()
    duplicate = [
        RawRecord(asset, "x", {}, {}),
        RawRecord(uuid4(), "y", {}, {}),
        RawRecord(asset, "x", {}, {}),  # breaks UNIQUE (batch_id, asset_id)
    ]
    with pytest.raises(Exception):  # noqa: B017 - any driver error; the point is no rows
        await Repository(engine).load(StubSource(), batch_id, duplicate)
    assert _rows(stack, batch_id) == []


async def test_catalogue_run_writes_one_row_per_endpoint(stack, engine) -> None:
    batch_id = uuid4()
    settings = _settings(stack, batch_id, SourceName.COINGECKO)
    result = await run_catalogues(settings, Repository(engine), StubCatalogues())
    assert (result.status, result.rows_written) == ("success", 2)
    with stack.connect("ingest_writer") as conn:
        for table, payload in (("coingecko_coins", "c"), ("coingecko_asset_platforms", "p")):
            rows = conn.execute(
                f"SELECT request_params->>'path', payload FROM raw.{table}"  # noqa: S608
                " WHERE batch_id = %s",
                (batch_id,),
            ).fetchall()
            assert [row[1] for row in rows] == [[{"id": payload}]]


async def test_failed_catalogue_load_writes_nothing(stack, engine) -> None:
    batch_id = uuid4()
    records = [
        *StubCatalogues().fetch_catalogues(),
        CatalogueRecord("coingecko_coins", {}, []),  # breaks UNIQUE (batch_id)
    ]
    with pytest.raises(Exception):  # noqa: B017 - any driver error; the point is no rows
        await Repository(engine).load_catalogues(StubCatalogues(), batch_id, records)
    with stack.connect("ingest_writer") as conn:
        for table in StubCatalogues.raw_tables:
            count = conn.execute(
                f"SELECT count(*) FROM raw.{table} WHERE batch_id = %s",  # noqa: S608
                (batch_id,),
            ).fetchone()[0]
            assert count == 0
