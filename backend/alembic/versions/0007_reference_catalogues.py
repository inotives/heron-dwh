"""CoinGecko catalogue raw tables and the commodity asset class (IP-0004).

A `coingecko` run lands two catalogue snapshots (D-o in IP-0004):

- `raw.coingecko_coins`: the response of `GET /coins/list?include_platform=true`.
- `raw.coingecko_asset_platforms`: the response of `GET /asset_platforms`.

Each run appends one row per table: `batch_id` (the job run id), the request
parameters, the full JSON array as `payload`, and `ingested_at`. Staging reads
the latest batch. `UNIQUE (batch_id)` keeps the grain of one row per run.

The tables are created as `migrator` in schema `raw`, so their grants come only
from the default privileges in init-roles.sql: `ingest_writer` gets INSERT and
SELECT (and the sequence), `dbt_transformer` gets SELECT, nobody else gets
anything, and nobody but the owner can UPDATE or DELETE. This revision adds no
grants.

`config.tracked_assets.asset_class` also accepts `commodity` (GOLD, SILVER in
the tracked-assets import). Downgrade refuses to run while a commodity asset
exists.

Revision ID: 0007_reference_catalogues
Revises: 0006_dbt_jobs
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007_reference_catalogues"
down_revision: str | None = "0006_dbt_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RAW_TABLES = ("coingecko_coins", "coingecko_asset_platforms")


def _create(table: str) -> str:
    # Table names are the fixed constants above, never input.
    return f"""
        CREATE TABLE raw.{table} (
            id bigserial NOT NULL,
            batch_id uuid NOT NULL,
            request_params jsonb NOT NULL,
            payload jsonb NOT NULL,
            ingested_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT {table}_pkey PRIMARY KEY (id),
            CONSTRAINT {table}_request_params_object
                CHECK (jsonb_typeof(request_params) = 'object'),
            CONSTRAINT {table}_payload_array CHECK (jsonb_typeof(payload) = 'array'),
            CONSTRAINT {table}_batch_key UNIQUE (batch_id)
        )
        """


GUARD = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM config.tracked_assets WHERE asset_class = 'commodity') THEN
        RAISE EXCEPTION 'config.tracked_assets holds commodity assets';
    END IF;
END
$$
"""


def upgrade() -> None:
    for table in RAW_TABLES:
        op.execute(_create(table))
        op.execute(f"CREATE INDEX {table}_ingested_idx ON raw.{table} (ingested_at)")
    op.execute("ALTER TABLE config.tracked_assets DROP CONSTRAINT tracked_assets_asset_class_check")
    op.execute(
        "ALTER TABLE config.tracked_assets ADD CONSTRAINT tracked_assets_asset_class_check "
        "CHECK (asset_class IN ('crypto', 'equity', 'etf', 'commodity'))"
    )


def downgrade() -> None:
    op.execute(GUARD)
    op.execute("ALTER TABLE config.tracked_assets DROP CONSTRAINT tracked_assets_asset_class_check")
    op.execute(
        "ALTER TABLE config.tracked_assets ADD CONSTRAINT tracked_assets_asset_class_check "
        "CHECK (asset_class IN ('crypto', 'equity', 'etf'))"
    )
    # Like 0005, the raw tables are dropped without a data guard: raw is a
    # replayable landing zone, unlike the audit history 0006 protects.
    for table in reversed(RAW_TABLES):
        op.execute(f"DROP TABLE raw.{table}")
