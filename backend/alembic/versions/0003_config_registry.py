"""Config registry: tracked assets, vendor mappings, starter seed (spec 5.3, D3).

The tables are created as `migrator` in schema `config`. Their grants come only
from the default privileges in init-roles.sql: `app_writer` gets SELECT,
INSERT, UPDATE and DELETE; `ingest_writer` and `dbt_transformer` get SELECT.
This revision adds no grants.

Rules kept in the database:
- `symbol` is stored trimmed and upper case, and is unique across active and
  inactive assets. There is no delete: `is_active = false` retires a row.
- A mapping ties one asset to one vendor id. An asset has at most one mapping
  per source, and a vendor id maps to at most one asset.
- `priority` orders sources for one asset; the lowest number wins (Phase 3).

The starter seed (BTC, ETH, AAPL, SPY) uses ON CONFLICT DO NOTHING, so running
it again adds nothing and never changes a row an engineer has edited.

Revision ID: 0003_config_registry
Revises: 0002_auth_schema
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0003_config_registry"
down_revision: str | None = "0002_auth_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCES = ("coingecko", "yahoo_finance")
ASSET_CLASSES = ("crypto", "equity", "etf")


def _in_list(values: Sequence[str]) -> str:
    # Fixed constants above, never input.
    return ", ".join(f"'{value}'" for value in values)


UPGRADE = (
    f"""
    CREATE TABLE config.tracked_assets (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        symbol text NOT NULL,
        name text NOT NULL,
        asset_class text NOT NULL,
        base_currency text NOT NULL DEFAULT 'USD',
        is_active boolean NOT NULL DEFAULT true,
        metadata jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT tracked_assets_pkey PRIMARY KEY (id),
        CONSTRAINT tracked_assets_symbol_normalized
            CHECK (symbol = upper(btrim(symbol)) AND char_length(symbol) BETWEEN 1 AND 32),
        CONSTRAINT tracked_assets_name_not_blank
            CHECK (btrim(name) <> '' AND char_length(name) <= 200),
        CONSTRAINT tracked_assets_asset_class_check
            CHECK (asset_class IN ({_in_list(ASSET_CLASSES)})),
        CONSTRAINT tracked_assets_base_currency_check CHECK (base_currency ~ '^[A-Z]{{3}}$'),
        CONSTRAINT tracked_assets_metadata_object CHECK (jsonb_typeof(metadata) = 'object')
    )
    """,
    "CREATE UNIQUE INDEX tracked_assets_symbol_key ON config.tracked_assets (symbol)",
    f"""
    CREATE TABLE config.asset_source_mappings (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        asset_id uuid NOT NULL,
        source_name text NOT NULL,
        external_id text NOT NULL,
        priority integer NOT NULL DEFAULT 1,
        is_active boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT asset_source_mappings_pkey PRIMARY KEY (id),
        CONSTRAINT asset_source_mappings_asset_id_fkey
            FOREIGN KEY (asset_id) REFERENCES config.tracked_assets (id),
        CONSTRAINT asset_source_mappings_source_name_check
            CHECK (source_name IN ({_in_list(SOURCES)})),
        CONSTRAINT asset_source_mappings_external_id_normalized
            CHECK (external_id = btrim(external_id) AND char_length(external_id) BETWEEN 1 AND 128),
        CONSTRAINT asset_source_mappings_priority_check CHECK (priority BETWEEN 1 AND 1000),
        CONSTRAINT asset_source_mappings_source_external_key UNIQUE (source_name, external_id),
        CONSTRAINT asset_source_mappings_asset_source_key UNIQUE (asset_id, source_name)
    )
    """,
)

# (symbol, name, asset_class) and (symbol, source_name, external_id, priority).
SEED_ASSETS = (
    ("BTC", "Bitcoin", "crypto"),
    ("ETH", "Ethereum", "crypto"),
    ("AAPL", "Apple Inc.", "equity"),
    ("SPY", "SPDR S&P 500 ETF Trust", "etf"),
)
SEED_MAPPINGS = (
    ("BTC", "coingecko", "bitcoin", 1),
    ("BTC", "yahoo_finance", "BTC-USD", 2),
    ("ETH", "coingecko", "ethereum", 1),
    ("ETH", "yahoo_finance", "ETH-USD", 2),
    ("AAPL", "yahoo_finance", "AAPL", 1),
    ("SPY", "yahoo_finance", "SPY", 1),
)

SEED_ASSET_SQL = """
    INSERT INTO config.tracked_assets (symbol, name, asset_class)
    VALUES (:symbol, :name, :asset_class)
    ON CONFLICT DO NOTHING
"""
SEED_MAPPING_SQL = """
    INSERT INTO config.asset_source_mappings (asset_id, source_name, external_id, priority)
    SELECT id, :source_name, :external_id, :priority
    FROM config.tracked_assets WHERE symbol = :symbol
    ON CONFLICT DO NOTHING
"""

DOWNGRADE = (
    "DROP TABLE config.asset_source_mappings",
    "DROP TABLE config.tracked_assets",
)


def seed(connection) -> None:
    """Insert the starter assets and mappings. Idempotent."""
    for symbol, name, asset_class in SEED_ASSETS:
        connection.execute(
            text(SEED_ASSET_SQL), {"symbol": symbol, "name": name, "asset_class": asset_class}
        )
    for symbol, source_name, external_id, priority in SEED_MAPPINGS:
        connection.execute(
            text(SEED_MAPPING_SQL),
            {
                "symbol": symbol,
                "source_name": source_name,
                "external_id": external_id,
                "priority": priority,
            },
        )


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)
    seed(op.get_bind())


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
