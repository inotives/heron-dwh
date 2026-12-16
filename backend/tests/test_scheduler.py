"""Scheduler: ingestion crons, skipped runs and the retention prune (IP-0003 T-0006)."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from src.core.config import Settings
from src.core.orchestrator import JobAlreadyActive, NoActiveMappings, OrchestratorUnavailable
from src.core.scheduler import JobScheduler, retention_cutoff
from src.sources import SourceName

NOW = datetime(2026, 12, 15, 0, 30, tzinfo=UTC)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "db_host": "db",
        "db_port": 5432,
        "db_name": "heron",
        "app_writer_password": "test-secret-not-real-writer",
        "mcp_reader_password": "test-secret-not-real-reader",
        "ingest_writer_password": "test-secret-not-real-ingest",
        "dbt_transformer_password": "test-secret-not-real-dbt",
        "jwt_secret_key": "test-secret-not-real-jwt-signing-key-0123456789",
        "seed_superadmin_email": "admin@example.com",
        "seed_superadmin_password": "test-secret-not-real-seed-admin",
    }
    return Settings(**{**values, **overrides})


class FakeOrchestrator:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.submitted: list[tuple] = []

    async def submit(self, source, trigger_type, triggered_by, days=None):
        if self.error is not None:
            raise self.error
        self.submitted.append((source, trigger_type, triggered_by, days))
        return "job-id"


class FakeEngine:
    def __init__(self) -> None:
        self.params: list[dict] = []

    def begin(self):
        engine = self

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute(self, statement, params):
                engine.params.append(params)

                class Result:
                    rowcount = 7

                return Result()

        return Conn()


def _scheduler(settings=None, orchestrator=None, leader=True, engine=None):
    return JobScheduler(
        settings or _settings(),
        orchestrator or FakeOrchestrator(),
        engine or FakeEngine(),
        is_leader=lambda: leader,
        clock=lambda: NOW,
    )


def test_ingestion_crons_are_off_by_default() -> None:
    assert _scheduler().job_ids() == ["prune-job-logs"]


def test_ingestion_crons_on_use_the_configured_utc_schedules() -> None:
    scheduler = _scheduler(
        _settings(ingest_schedule_enabled=True, ingest_schedule_coingecko="5 2 * * *")
    )
    assert scheduler.job_ids() == ["ingest-coingecko", "ingest-yahoo_finance", "prune-job-logs"]
    job = scheduler.scheduler.get_job("ingest-coingecko")
    fire = job.trigger.get_next_fire_time(None, NOW)
    assert fire == datetime(2026, 12, 15, 2, 5, tzinfo=UTC)
    yahoo = scheduler.scheduler.get_job("ingest-yahoo_finance")
    assert yahoo.trigger.get_next_fire_time(None, NOW) == datetime(2026, 12, 15, 1, 15, tzinfo=UTC)
    assert job.max_instances == 1 and job.coalesce is True


async def test_scheduled_run_submits_as_schedule() -> None:
    orchestrator = FakeOrchestrator()
    await _scheduler(orchestrator=orchestrator).run_scheduled(SourceName.COINGECKO)
    assert orchestrator.submitted == [(SourceName.COINGECKO, "schedule", None, None)]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (JobAlreadyActive(), "a job is already active"),
        (NoActiveMappings(), "no active mappings"),
        (OrchestratorUnavailable(), "Docker unavailable"),
        (RuntimeError("boom test-secret-not-real-x"), "failed to submit (RuntimeError)"),
    ],
)
async def test_scheduled_run_is_skipped_and_logged(error, message, caplog) -> None:
    caplog.set_level(logging.INFO)
    await _scheduler(orchestrator=FakeOrchestrator(error)).run_scheduled(SourceName.YAHOO_FINANCE)
    assert "scheduled yahoo_finance run" in caplog.text
    assert message in caplog.text
    assert "test-secret-not-real" not in caplog.text


async def test_nothing_runs_without_the_coordinator_lock() -> None:
    orchestrator, engine = FakeOrchestrator(), FakeEngine()
    scheduler = _scheduler(orchestrator=orchestrator, engine=engine, leader=False)
    await scheduler.run_scheduled(SourceName.COINGECKO)
    assert await scheduler.prune() is None
    assert orchestrator.submitted == []
    assert engine.params == []


async def test_prune_deletes_strictly_older_than_retention() -> None:
    engine = FakeEngine()
    deleted = await _scheduler(_settings(job_log_retention_days=30), engine=engine).prune()
    assert deleted == 7
    assert engine.params == [{"cutoff": NOW - timedelta(days=30)}]


def test_retention_cutoff_boundary() -> None:
    cutoff = retention_cutoff(NOW, 30)
    assert cutoff == datetime(2026, 11, 15, 0, 30, tzinfo=UTC)
    # "ts < cutoff": a line exactly 30 days old is kept, one microsecond older goes.
    assert not cutoff < cutoff
    assert cutoff - timedelta(microseconds=1) < cutoff
