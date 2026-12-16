"""Ingestion and dbt triggers, job runs and job logs for ``data_engineer``+.

IP-0003 added ingestion triggers; IP-0004 adds ``POST /api/v1/dbt/trigger``,
which queues a full ``dbt build`` into the coalescing dbt queue.

Reads use the ``app_writer`` pool (D8). Triggers accept a login JWT or a PAT,
so scripts can start runs. Responses carry only the job record and its stored
log lines: never container ``Env``, inspect output or connection data.
"""

import logging
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.api.v1.common import AppWriter, not_found, require_data_engineer
from src.core.auth import CurrentUser
from src.core.orchestrator import (
    JobAlreadyActive,
    NoActiveMappings,
    Orchestrator,
    OrchestratorUnavailable,
)
from src.sources import SourceName

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1",
    tags=["jobs"],
    dependencies=[Depends(require_data_engineer)],
)


class TriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int | None = Field(default=None, ge=1, le=365)


class JobResponse(BaseModel):
    id: UUID
    job_type: str
    source_name: str | None
    status: str
    trigger_type: str
    triggered_by: UUID | None
    days: int | None
    container_name: str | None
    exit_code: int | None
    failure_reason: str | None
    result: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobLogLine(BaseModel):
    seq: int
    stream: str
    ts: datetime
    line: str


class JobLogsResponse(BaseModel):
    job_id: UUID
    lines: list[JobLogLine]
    next_after_seq: int


_JOB_COLUMNS = (
    "id, job_type, source_name, status, trigger_type, triggered_by, "
    "(args->>'days')::int AS days, container_name, exit_code, failure_reason, "
    "metadata->'result' AS result, created_at, started_at, finished_at"
)


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


async def load_job(engine: AsyncEngine, job_id: UUID) -> JobResponse | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {_JOB_COLUMNS} FROM audit.job_runs WHERE id = :id"),  # noqa: S608 - fixed columns
                {"id": job_id},
            )
        ).first()
    return JobResponse(**row._asdict()) if row is not None else None


@router.post(
    "/sources/{source}/trigger",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobResponse,
)
async def trigger(
    source: SourceName,
    engine: AppWriter,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
    user: Annotated[CurrentUser, Depends(require_data_engineer)],
    body: Annotated[TriggerRequest | None, Body()] = None,
) -> JobResponse:
    """Start one ingestion run. ``409`` if the source has an active job, or if a
    per-asset source (``yahoo_finance``) has no active mapping; a catalogue
    source (``coingecko``) needs none. ``503`` while Docker or the coordinator
    lock is unavailable."""
    days = body.days if body is not None else None
    try:
        job_id = await orchestrator.submit(source, "manual", user.id, days)
    except OrchestratorUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="job launcher unavailable"
        ) from None
    except NoActiveMappings:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="no active mappings"
        ) from None
    except JobAlreadyActive:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="a job for this source is already active"
        ) from None
    logger.info("manual %s run submitted as job %s", source.value, job_id)
    job = await load_job(engine, job_id)
    if job is None:  # pragma: no cover - the row was just created
        raise not_found()
    return job


@router.post(
    "/dbt/trigger",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobResponse,
)
async def trigger_dbt(
    engine: AppWriter,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
    user: Annotated[CurrentUser, Depends(require_data_engineer)],
) -> JobResponse:
    """Queue a full ``dbt build`` (IP-0004 D-e). Returns the queued dbt job: the
    existing ``PENDING`` one when the request joined it. ``503`` while Docker or
    the coordinator lock is unavailable."""
    try:
        enqueued = await orchestrator.enqueue_dbt(user.id)
    except OrchestratorUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="job launcher unavailable"
        ) from None
    logger.info(
        "manual dbt build %s job %s",
        "joined" if enqueued.coalesced else "queued as",
        enqueued.job_id,
    )
    job = await load_job(engine, enqueued.job_id)
    if job is None:  # pragma: no cover - the row was just written
        raise not_found()
    return job


@router.get("/jobs", response_model=list[JobResponse])
async def list_jobs(
    engine: AppWriter,
    source: SourceName | None = None,
    job_type: Annotated[str | None, Query(pattern="^(ingest|dbt)$")] = None,
    job_status: Annotated[
        str | None, Query(alias="status", pattern="^(PENDING|RUNNING|SUCCESS|FAILED)$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[JobResponse]:
    """Job runs, newest first."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                f"SELECT {_JOB_COLUMNS} FROM audit.job_runs"  # noqa: S608 - fixed columns
                " WHERE (CAST(:source AS text) IS NULL OR source_name = :source)"
                " AND (CAST(:job_type AS text) IS NULL OR job_type = :job_type)"
                " AND (CAST(:status AS text) IS NULL OR status = :status)"
                " ORDER BY created_at DESC, id LIMIT :limit"
            ),
            {
                "source": source.value if source else None,
                "job_type": job_type,
                "status": job_status,
                "limit": limit,
            },
        )
        return [JobResponse(**row._asdict()) for row in rows]


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: UUID, engine: AppWriter) -> JobResponse:
    job = await load_job(engine, job_id)
    if job is None:
        raise not_found()
    return job


@router.get("/jobs/{job_id}/logs", response_model=JobLogsResponse)
async def get_job_logs(
    job_id: UUID,
    engine: AppWriter,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
) -> JobLogsResponse:
    """Stored log lines after ``after_seq``, in order. Lines are redacted and
    capped before they are stored."""
    async with engine.connect() as conn:
        exists = await conn.scalar(
            text("SELECT 1 FROM audit.job_runs WHERE id = :id"), {"id": job_id}
        )
        if exists is None:
            raise not_found()
        rows = await conn.execute(
            text(
                "SELECT seq, stream, ts, line FROM audit.job_logs"
                " WHERE job_run_id = :id AND seq > :after ORDER BY seq LIMIT :limit"
            ),
            {"id": job_id, "after": after_seq, "limit": limit},
        )
        lines = [JobLogLine(**row._asdict()) for row in rows]
    return JobLogsResponse(
        job_id=job_id, lines=lines, next_after_seq=lines[-1].seq if lines else after_seq
    )
