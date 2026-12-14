"""Auth schema: users, auth accounts and Personal Access Tokens (spec 4.1, D12).

The tables are created as `migrator` in schema `auth`. Their grants come only
from the default privileges in init-roles.sql: `app_writer` gets SELECT,
INSERT, UPDATE and DELETE; no other role gets access. This revision adds no
grants. The enum type keeps PostgreSQL's default PUBLIC USAGE.

Emails are stored normalized (trimmed, lowercase); a CHECK constraint rejects
any other form, and uniqueness is on the stored value. `token_prefix` is the
8 characters after `heron_pat_` and is not unique; `token_hash` is.

Revision ID: 0002_auth_schema
Revises: 0001_baseline
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_auth_schema"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    """
    CREATE TYPE auth.user_role AS ENUM ('super_admin', 'data_engineer', 'data_analyst')
    """,
    """
    CREATE TABLE auth.users (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        email text NOT NULL,
        display_name text,
        role auth.user_role NOT NULL,
        is_active boolean NOT NULL DEFAULT true,
        sessions_valid_after timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT users_pkey PRIMARY KEY (id),
        CONSTRAINT users_email_normalized CHECK (email = lower(btrim(email)))
    )
    """,
    "CREATE UNIQUE INDEX users_email_key ON auth.users (email)",
    """
    CREATE TABLE auth.auth_accounts (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        user_id uuid NOT NULL,
        provider text NOT NULL,
        provider_subject text NOT NULL,
        password_hash text,
        metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT auth_accounts_pkey PRIMARY KEY (id),
        CONSTRAINT auth_accounts_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users (id),
        CONSTRAINT auth_accounts_provider_subject_key UNIQUE (provider, provider_subject)
    )
    """,
    "CREATE INDEX auth_accounts_user_id_idx ON auth.auth_accounts (user_id)",
    """
    CREATE TABLE auth.personal_access_tokens (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        user_id uuid NOT NULL,
        name text NOT NULL,
        token_prefix text NOT NULL,
        token_hash text NOT NULL,
        expires_at timestamptz NOT NULL,
        last_used_at timestamptz,
        revoked_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT personal_access_tokens_pkey PRIMARY KEY (id),
        CONSTRAINT personal_access_tokens_user_id_fkey
            FOREIGN KEY (user_id) REFERENCES auth.users (id),
        CONSTRAINT personal_access_tokens_token_hash_key UNIQUE (token_hash)
    )
    """,
    "CREATE INDEX personal_access_tokens_user_id_idx ON auth.personal_access_tokens (user_id)",
    """
    CREATE INDEX personal_access_tokens_token_prefix_idx
        ON auth.personal_access_tokens (token_prefix)
    """,
)

DOWNGRADE = (
    "DROP TABLE auth.personal_access_tokens",
    "DROP TABLE auth.auth_accounts",
    "DROP TABLE auth.users",
    "DROP TYPE auth.user_role",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
