"""Processing pipelines and their live event stream (SSE)."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentPrincipal, Database, StreamingPrincipal
from app.db.session import SessionLocal
from app.models.pipelines import TERMINAL_JOB_STATUSES
from app.models.tenancy import EnforcementState
from app.schemas import PipelineCreate, PipelineDetail, PipelineExecutionOut, PipelineSummary
from app.services import pipelines, tenancy

router = APIRouter(tags=["Pipelines"])
STREAM_MAX_SECONDS = 15 * 60  # clients reconnect with Last-Event-ID; bounds connection lifetime


@router.post("/pipeline-executions", status_code=status.HTTP_202_ACCEPTED, response_model=PipelineExecutionOut,
             summary="Start an asynchronous media-processing pipeline")
def start(request: PipelineCreate, principal: CurrentPrincipal, db: Database, response: Response) -> PipelineExecutionOut:
    execution = pipelines.start(db, principal, request)
    response.headers["Location"] = f"/api/v1/pipeline-executions/{execution.id}"
    return execution


@router.get("/pipeline-executions", response_model=list[PipelineExecutionOut], summary="Recent tenant executions")
def list_executions(principal: CurrentPrincipal, db: Database, limit: int = Query(default=100, ge=1, le=500),
                    status_filter: str | None = Query(default=None, alias="status", max_length=30),
                    before: str | None = Query(default=None, max_length=36)) -> list[PipelineExecutionOut]:
    return pipelines.list_executions(db, principal, limit=limit, status=status_filter, before=before)


@router.get("/pipeline-executions/{execution_id}", response_model=PipelineDetail,
            summary="One execution with stage attempts and derived outputs")
def detail(execution_id: str, principal: CurrentPrincipal, db: Database) -> PipelineDetail:
    return pipelines.detail(db, principal, execution_id)


@router.post("/pipeline-executions/{execution_id}/cancel", response_model=PipelineExecutionOut,
             status_code=status.HTTP_202_ACCEPTED,
             summary="Cancel: queued runs stop immediately, running media processes are terminated within seconds",
             responses={200: {"model": PipelineExecutionOut, "description": "Already finished, or cancelled at once (was queued)"},
                        202: {"description": "Cancellation requested; the run reaches `cancelled` asynchronously"}})
def cancel(execution_id: str, principal: CurrentPrincipal, db: Database, response: Response) -> PipelineExecutionOut:
    execution = pipelines.cancel(db, principal, execution_id)
    response.headers["Location"] = f"/api/v1/pipeline-executions/{execution.id}"
    if execution.status in TERMINAL_JOB_STATUSES:
        response.status_code = status.HTTP_200_OK
    return execution


@router.post("/pipeline-executions/{execution_id}/retry", status_code=status.HTTP_202_ACCEPTED,
             response_model=PipelineExecutionOut, summary="Retry a failed, cancelled or dead-lettered execution")
def retry(execution_id: str, principal: CurrentPrincipal, db: Database, response: Response) -> PipelineExecutionOut:
    execution = pipelines.retry(db, principal, execution_id)
    response.headers["Location"] = f"/api/v1/pipeline-executions/{execution.id}"
    return execution


@router.get("/pipeline-statistics", response_model=PipelineSummary, summary="Aggregate pipeline metrics for the dashboard")
def summary(principal: CurrentPrincipal, db: Database) -> PipelineSummary:
    return pipelines.summary(db, principal)


@router.get("/pipeline-summary", response_model=PipelineSummary, deprecated=True,
            summary="Deprecated alias of GET /pipeline-statistics")
def summary_legacy(principal: CurrentPrincipal, db: Database, response: Response) -> PipelineSummary:
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = '</api/v1/pipeline-statistics>; rel="successor-version"'
    return pipelines.summary(db, principal)


@router.get("/pipeline-events", summary="Persisted events (reconnect, audit, timelines)")
def list_events(principal: CurrentPrincipal, db: Database, after_id: int = Query(default=0, ge=0),
                execution_id: str | None = Query(default=None, max_length=36),
                limit: int = Query(default=200, ge=1, le=1000)) -> list[dict[str, Any]]:
    return pipelines.events_after(db, principal.tenant_id, after_id, execution_id=execution_id, limit=limit)


@router.get("/pipeline-events/stream", summary="Tenant-scoped live pipeline events (Server-Sent Events)",
            response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}},
                             "description": "`id:`/`event:`/`data:` frames; `data` is a JSON pipeline event"}},
            description="Reconnect with `Last-Event-ID` header or `last_event_id`. DB polling runs in a worker thread, "
                        "never on the event loop; idle connections receive keep-alive comments.")
def stream(request: Request, principal: StreamingPrincipal, last_event_id: int = Query(default=0, ge=0),
           execution_id: str | None = Query(default=None, max_length=36)) -> StreamingResponse:
    header_id = request.headers.get("last-event-id", "")
    cursor_start = int(header_id) if header_id.isdigit() else last_event_id
    tenant_id = principal.tenant_id

    def fetch(after: int) -> tuple[list[dict[str, Any]], bool]:
        with SessionLocal() as db:
            suspended = tenancy.enforcement_state(db, tenant_id).state == EnforcementState.SUSPENDED.value
            return pipelines.events_after(db, tenant_id, after, execution_id=execution_id, limit=200), suspended

    async def generator():
        cursor = cursor_start
        idle = 0.0
        elapsed = 0.0
        yield "retry: 3000\n\n"
        while elapsed < STREAM_MAX_SECONDS:
            if await request.is_disconnected():
                return
            events, suspended = await run_in_threadpool(fetch, cursor)
            if suspended and not principal.is_platform_admin:
                # Enforcement reaches long-lived connections too, not only new requests.
                yield 'event: tenant.suspended\ndata: {"reason":"tenant_suspended"}\n\n'
                return
            for event in events:
                cursor = event["id"]
                yield f"id: {event['id']}\nevent: {event['type']}\ndata: {json.dumps(event, separators=(',', ':'), default=str)}\n\n"
            delay = 0.5 if events else min(3.0, 1.0 + idle)
            idle = 0.0 if events else idle + 0.5
            if not events and idle >= 10:
                yield ": keep-alive\n\n"
                idle = 0.0
            await asyncio.sleep(delay)
            elapsed += delay

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
