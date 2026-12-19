"""Personal Access Tokens may never expire (IP-0006, D22 as amended).

`auth.personal_access_tokens.expires_at` becomes nullable: `NULL` means the
token never expires. It stays valid until it is revoked or its user is turned
off. This revision adds no grants and changes no other column.

Downgrade refuses to run while a never-expiring token exists, because giving
it an expiry would silently change what its owner chose.

Revision ID: 0008_pat_optional_expiry
Revises: 0007_reference_catalogues
Create Date: 2026-12-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_pat_optional_expiry"
down_revision: str | None = "0007_reference_catalogues"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUARD = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM auth.personal_access_tokens WHERE expires_at IS NULL) THEN
        RAISE EXCEPTION 'downgrade refused: never-expiring personal access tokens exist';
    END IF;
END
$$
"""


def upgrade() -> None:
    op.execute("ALTER TABLE auth.personal_access_tokens ALTER COLUMN expires_at DROP NOT NULL")


def downgrade() -> None:
    op.execute(GUARD)
    op.execute("ALTER TABLE auth.personal_access_tokens ALTER COLUMN expires_at SET NOT NULL")
