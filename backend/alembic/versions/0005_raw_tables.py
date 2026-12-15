"""Raw landing tables for coingecko and yahoo_finance (spec 5.2, D17, D19).

One row per asset per ingestion run: the vendor's full response for that asset
in `payload`, the request window in `request_params`, and `batch_id` set to the
job run id (IP-0003). Phase 3 staging unpacks and deduplicates the payloads.

The tables are created as `migrator` in schema `raw`. Their grants come only
from the default privileges in init-roles.sql: `ingest_writer` gets INSERT and
SELECT (and its sequence), `dbt_transformer` gets SELECT. Nobody but the owner
can UPDATE or DELETE, so raw stays append-only at runtime. `app_writer` and
`mcp_reader` get nothing. This revision adds no grants.

`UNIQUE (batch_id, asset_id)` enforces the grain: a worker bug that writes an
asset twice in one run fails the run instead of adding duplicates.

There is no foreign key to `config`: raw is an independent landing zone, and
the ids are the values the worker saw when it ran.

Revision ID: 0005_raw_tables
Revises: 0004_audit_jobs
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_raw_tables"
down_revision: str | None = "0004_audit_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RAW_TABLES = ("coingecko_market_chart", "yahoo_finance_ohlcv")


def _create(table: str) -> tuple[str, ...]:
    # Table names are the fixed constants above, never input.
    return (
        f"""
        CREATE TABLE raw.{table} (
            id bigserial NOT NULL,
            batch_id uuid NOT NULL,
            asset_id uuid NOT NULL,
            external_id text NOT NULL,
            request_params jsonb NOT NULL,
            payload jsonb NOT NULL,
            ingested_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT {table}_pkey PRIMARY KEY (id),
            CONSTRAINT {table}_request_params_object
                CHECK (jsonb_typeof(request_params) = 'object'),
            CONSTRAINT {table}_batch_asset_key UNIQUE (batch_id, asset_id)
        )
        """,
        f"CREATE INDEX {table}_asset_ingested_idx ON raw.{table} (asset_id, ingested_at)",
    )


def upgrade() -> None:
    for table in RAW_TABLES:
        for statement in _create(table):
            op.execute(statement)


def downgrade() -> None:
    for table in reversed(RAW_TABLES):
        op.execute(f"DROP TABLE raw.{table}")
