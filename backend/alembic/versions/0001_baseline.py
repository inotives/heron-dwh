"""Baseline: protect the migration version table.

Alembic creates audit.alembic_version as `migrator` in this run. The default
privileges in init-roles.sql then give `app_writer` SELECT, INSERT, UPDATE and
DELETE on it. This revision revokes them, so the runtime role cannot rewrite
migration state. It creates no tables (IP-0001 decision 7).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("REVOKE ALL ON TABLE audit.alembic_version FROM app_writer")


def downgrade() -> None:
    # Intentionally empty: re-granting app_writer write access to the version
    # table would restore an unsafe state. The table stays owned by migrator.
    pass
