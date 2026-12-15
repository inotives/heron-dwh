"""dbt jobs and the coalescing dbt queue in audit.job_runs (spec 6, D5; IP-0004).

Widens the Phase 2 job table for dbt jobs:

- `job_type` allows `dbt`; `trigger_type` allows `dag` (a dbt job queued by
  a successful ingestion job).
- A dbt job has no `source_name`: one dbt build covers every source.
- The coalescing queue lives in this table: at most one PENDING and at most
  one RUNNING dbt job. Each limit is its own partial unique index on
  `job_type`, because the Phase 2 index on `(job_type, source_name)` treats
  the NULL `source_name` of dbt jobs as distinct values.

Downgrade restores the Phase 2 checks. It refuses to run while any `dbt` job
or `dag` trigger row exists, because it never deletes audit history.

The table keeps its grants (default privileges in init-roles.sql); this
revision adds none.

Revision ID: 0006_dbt_jobs
Revises: 0005_raw_tables
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_dbt_jobs"
down_revision: str | None = "0005_raw_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    "ALTER TABLE audit.job_runs DROP CONSTRAINT job_runs_job_type_check",
    "ALTER TABLE audit.job_runs ADD CONSTRAINT job_runs_job_type_check "
    "CHECK (job_type IN ('ingest', 'dbt'))",
    "ALTER TABLE audit.job_runs DROP CONSTRAINT job_runs_trigger_type_check",
    "ALTER TABLE audit.job_runs ADD CONSTRAINT job_runs_trigger_type_check "
    "CHECK (trigger_type IN ('manual', 'schedule', 'dag'))",
    "ALTER TABLE audit.job_runs ADD CONSTRAINT job_runs_dbt_no_source_check "
    "CHECK (job_type <> 'dbt' OR source_name IS NULL)",
    "CREATE UNIQUE INDEX job_runs_one_pending_dbt ON audit.job_runs (job_type) "
    "WHERE job_type = 'dbt' AND status = 'PENDING'",
    "CREATE UNIQUE INDEX job_runs_one_running_dbt ON audit.job_runs (job_type) "
    "WHERE job_type = 'dbt' AND status = 'RUNNING'",
)

GUARD = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM audit.job_runs WHERE job_type = 'dbt' OR trigger_type = 'dag'
    ) THEN
        RAISE EXCEPTION 'audit.job_runs holds dbt jobs; downgrade would lose audit history';
    END IF;
END
$$
"""

DOWNGRADE = (
    GUARD,
    "DROP INDEX audit.job_runs_one_running_dbt",
    "DROP INDEX audit.job_runs_one_pending_dbt",
    "ALTER TABLE audit.job_runs DROP CONSTRAINT job_runs_dbt_no_source_check",
    "ALTER TABLE audit.job_runs DROP CONSTRAINT job_runs_trigger_type_check",
    "ALTER TABLE audit.job_runs ADD CONSTRAINT job_runs_trigger_type_check "
    "CHECK (trigger_type IN ('manual', 'schedule'))",
    "ALTER TABLE audit.job_runs DROP CONSTRAINT job_runs_job_type_check",
    "ALTER TABLE audit.job_runs ADD CONSTRAINT job_runs_job_type_check "
    "CHECK (job_type IN ('ingest'))",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
