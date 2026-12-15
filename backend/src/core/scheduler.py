"""Daily ingestion crons and the job-log retention prune (IP-0003).

The scheduler always runs, for the retention prune. The ingestion crons are
added only when ``INGEST_SCHEDULE_ENABLED=true``, so dev and test stacks never
call vendors unless asked. Both steps act only while this backend holds the
coordinator lock; otherwise they are skipped and logged.

A scheduled run is skipped, never queued, when Docker is unavailable, the
source has no active mapping, or the source already has an active job.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import Settings
from src.core.orchestrator import (
    JobAlreadyActive,
    NoActiveMappings,
    Orchestrator,
    OrchestratorUnavailable,
)
from src.sources import SourceName

logger = logging.getLogger(__name__)

PRUNE_SCHEDULE: Final = "30 0 * * *"  # daily, UTC
MISFIRE_GRACE_SECONDS: Final = 3600


def retention_cutoff(now: datetime, days: int) -> datetime:
    """Log lines older than this (strictly) are deleted."""
    return now - timedelta(days=days)


class JobScheduler:
    def __init__(
        self,
        settings: Settings,
        orchestrator: Orchestrator,
        engine: AsyncEngine,
        is_leader: Callable[[], bool],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._orchestrator = orchestrator
        self._engine = engine
        self._is_leader = is_leader
        self._clock = clock
        self.scheduler = AsyncIOScheduler(timezone=UTC)
        options = {
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": MISFIRE_GRACE_SECONDS,
        }
        self.scheduler.add_job(
            self.prune,
            CronTrigger.from_crontab(PRUNE_SCHEDULE, timezone=UTC),
            id="prune-job-logs",
            **options,
        )
        if settings.ingest_schedule_enabled:
            crons = {
                SourceName.COINGECKO: settings.ingest_schedule_coingecko,
                SourceName.YAHOO_FINANCE: settings.ingest_schedule_yahoo_finance,
            }
            for source, cron in crons.items():
                self.scheduler.add_job(
                    self.run_scheduled,
                    CronTrigger.from_crontab(cron, timezone=UTC),
                    args=[source],
                    id=f"ingest-{source.value}",
                    **options,
                )

    def job_ids(self) -> list[str]:
        return sorted(job.id for job in self.scheduler.get_jobs())

    def start(self) -> None:
        self.scheduler.start()
        logger.info("scheduler: started (%s)", ", ".join(self.job_ids()))

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def run_scheduled(self, source: SourceName) -> None:
        """Submit one scheduled ingestion run, or skip it with a log line."""
        if not self._is_leader():
            logger.info("scheduled %s run skipped: not the coordinator", source.value)
            return
        try:
            job_id = await self._orchestrator.submit(source, "schedule", None)
        except OrchestratorUnavailable:
            logger.warning("scheduled %s run skipped: Docker unavailable", source.value)
        except NoActiveMappings:
            logger.info("scheduled %s run skipped: no active mappings", source.value)
        except JobAlreadyActive:
            logger.info("scheduled %s run skipped: a job is already active", source.value)
        except Exception as exc:
            logger.error("scheduled %s run failed to submit (%s)", source.value, type(exc).__name__)
        else:
            logger.info("scheduled %s run submitted as job %s", source.value, job_id)

    async def prune(self) -> int | None:
        """Delete ``audit.job_logs`` rows past retention; keeps ``audit.job_runs``."""
        if not self._is_leader():
            logger.info("log prune skipped: not the coordinator")
            return None
        cutoff = retention_cutoff(self._clock(), self._settings.job_log_retention_days)
        try:
            async with self._engine.begin() as conn:
                result = await conn.execute(
                    text("DELETE FROM audit.job_logs WHERE ts < :cutoff"), {"cutoff": cutoff}
                )
        except Exception as exc:
            logger.error("log prune failed (%s)", type(exc).__name__)
            return None
        logger.info("log prune: %d lines deleted", result.rowcount)
        return result.rowcount
