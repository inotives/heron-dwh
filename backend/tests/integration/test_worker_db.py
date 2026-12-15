"""The worker's database access as `ingest_writer` (IP-0003 T-0004).

Runs the worker's Repository and run_ingest() against the real test database,
with a fake vendor: active mappings are read through ingest_writer's SELECT on
config, rows land in raw with the run's batch_id, and a failed load writes
nothing (one transaction). Rows are tagged with fresh batch ids; raw is
append-only, so the session teardown (`down -v`) removes them.
"""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.sources import SourceName
from src.sources.base import AssetTarget, BaseSource, FetchWindow, RawRecord
from src.worker import Repository, WorkerSettings, run_ingest
from tests.integration.conftest import DB_NAME, ComposeStack

pytestmark = pytest.mark.integration


class StubSource(BaseSource):
    name = SourceName.COINGECKO
    raw_table = "coingecko_market_chart"

    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        return RawRecord(asset.asset_id, asset.external_id, window.describe(), {"prices": [[1, 2]]})

    def validate(self, record: RawRecord) -> RawRecord:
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


def _settings(stack: ComposeStack, batch_id: UUID) -> WorkerSettings:
    return WorkerSettings(
        db_host=stack.host,
        db_port=stack.port,
        db_name=DB_NAME,
        ingest_writer_password=stack.passwords["ingest_writer"],
        heron_job_run_id=batch_id,
        heron_source=SourceName.COINGECKO,
        heron_lookback_days=7,
    )


def _rows(stack: ComposeStack, batch_id: UUID) -> list[tuple]:
    with stack.connect("ingest_writer") as conn:
        return conn.execute(
            "SELECT external_id, request_params->>'days', payload "
            "FROM raw.coingecko_market_chart WHERE batch_id = %s ORDER BY external_id",
            (batch_id,),
        ).fetchall()


async def test_reads_active_coingecko_mappings(engine) -> None:
    targets = await Repository(engine).active_targets(SourceName.COINGECKO)
    assert {(t.symbol, t.external_id, t.base_currency) for t in targets} >= {
        ("BTC", "bitcoin", "USD"),
        ("ETH", "ethereum", "USD"),
    }
    yahoo = await Repository(engine).active_targets(SourceName.YAHOO_FINANCE)
    assert {t.external_id for t in yahoo} >= {"BTC-USD", "ETH-USD", "AAPL", "SPY"}


async def test_run_writes_one_row_per_asset_with_the_batch_id(stack, engine) -> None:
    batch_id = uuid4()
    result = await run_ingest(_settings(stack, batch_id), Repository(engine), StubSource())
    assert result.status == "success"
    rows = _rows(stack, batch_id)
    assert len(rows) == result.rows_written >= 2
    assert {row[0] for row in rows} >= {"bitcoin", "ethereum"}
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
