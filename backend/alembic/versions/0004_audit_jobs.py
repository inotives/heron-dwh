"""Audit job tables: job_runs (lifecycle) and job_logs (streamed lines) (spec 6, D14).

The tables are created as `migrator` in schema `audit`. Their grants come only
from the default privileges in init-roles.sql: `app_writer` gets SELECT,
INSERT, UPDATE and DELETE (and its sequence), because the orchestrator in the
backend writes every audit row (D17). Workers get nothing here. This revision
adds no grants.

Rules kept in the database:
- One active job per (job_type, source_name): a partial unique index on rows
  with status PENDING or RUNNING. A second trigger fails on it (409).
- A FAILED job has a failure_reason from a fixed list; no other status has one.
- A finished job (SUCCESS or FAILED) has finished_at; an unfinished one has not.
- A RUNNING job has started_at; reconciliation times it out from there.
- job_logs lines are ordered by seq within a job, and deleted with their job.
  Retention prunes job_logs by ts and keeps job_runs.

Phase 2 has only the `ingest` job type; Phase 3 widens the CHECK for `dbt`.

Revision ID: 0004_audit_jobs
Revises: 0003_config_registry
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_audit_jobs"
down_revision: str | None = "0003_config_registry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_TYPES = ("ingest",)
STATUSES = ("PENDING", "RUNNING", "SUCCESS", "FAILED")
TRIGGER_TYPES = ("manual", "schedule")
INGEST_SOURCES = ("coingecko", "yahoo_finance")
FAILURE_REASONS = (
    "worker_failed",
    "invalid_result",
    "timeout",
    "launch_failed",
    "orchestrator_restarted_or_container_lost",
)
STREAMS = ("stdout", "stderr")
MAX_LINE_CHARS = 8192


def _in_list(values: Sequence[str]) -> str:
    # Fixed constants above, never input.
    return ", ".join(f"'{value}'" for value in values)


UPGRADE = (
    f"""
    CREATE TABLE audit.job_runs (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        job_type text NOT NULL,
        source_name text,
        status text NOT NULL DEFAULT 'PENDING',
        trigger_type text NOT NULL,
        triggered_by uuid,
        args jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        container_name text,
        exit_code integer,
        failure_reason text,
        metadata jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz,
        finished_at timestamptz,
        CONSTRAINT job_runs_pkey PRIMARY KEY (id),
        CONSTRAINT job_runs_triggered_by_fkey
            FOREIGN KEY (triggered_by) REFERENCES auth.users (id),
        CONSTRAINT job_runs_job_type_check CHECK (job_type IN ({_in_list(JOB_TYPES)})),
        CONSTRAINT job_runs_status_check CHECK (status IN ({_in_list(STATUSES)})),
        CONSTRAINT job_runs_trigger_type_check
            CHECK (trigger_type IN ({_in_list(TRIGGER_TYPES)})),
        CONSTRAINT job_runs_ingest_source_check
            CHECK (
                job_type <> 'ingest'
                OR (source_name IS NOT NULL AND source_name IN ({_in_list(INGEST_SOURCES)}))
            ),
        CONSTRAINT job_runs_failure_reason_check
            CHECK (failure_reason IS NULL OR failure_reason IN ({_in_list(FAILURE_REASONS)})),
        CONSTRAINT job_runs_failed_has_reason
            CHECK ((status = 'FAILED') = (failure_reason IS NOT NULL)),
        CONSTRAINT job_runs_finished_at_check
            CHECK ((status IN ('SUCCESS', 'FAILED')) = (finished_at IS NOT NULL)),
        CONSTRAINT job_runs_running_has_started_at
            CHECK (status <> 'RUNNING' OR started_at IS NOT NULL),
        CONSTRAINT job_runs_args_object CHECK (jsonb_typeof(args) = 'object'),
        CONSTRAINT job_runs_metadata_object CHECK (jsonb_typeof(metadata) = 'object')
    )
    """,
    """
    CREATE UNIQUE INDEX job_runs_one_active_per_source
        ON audit.job_runs (job_type, source_name)
        WHERE status IN ('PENDING', 'RUNNING')
    """,
    "CREATE INDEX job_runs_created_at_idx ON audit.job_runs (created_at DESC)",
    f"""
    CREATE TABLE audit.job_logs (
        id bigserial NOT NULL,
        job_run_id uuid NOT NULL,
        seq integer NOT NULL,
        stream text NOT NULL,
        ts timestamptz NOT NULL DEFAULT now(),
        line text NOT NULL,
        CONSTRAINT job_logs_pkey PRIMARY KEY (id),
        CONSTRAINT job_logs_job_run_id_fkey
            FOREIGN KEY (job_run_id) REFERENCES audit.job_runs (id) ON DELETE CASCADE,
        CONSTRAINT job_logs_job_run_seq_key UNIQUE (job_run_id, seq),
        CONSTRAINT job_logs_seq_positive CHECK (seq >= 1),
        CONSTRAINT job_logs_stream_check CHECK (stream IN ({_in_list(STREAMS)})),
        CONSTRAINT job_logs_line_length CHECK (char_length(line) <= {MAX_LINE_CHARS})
    )
    """,
    "CREATE INDEX job_logs_ts_idx ON audit.job_logs (ts)",
)

DOWNGRADE = (
    "DROP TABLE audit.job_logs",
    "DROP TABLE audit.job_runs",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
