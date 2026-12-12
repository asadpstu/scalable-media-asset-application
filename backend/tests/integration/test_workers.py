"""Worker-side reliability: real pipeline, scoped termination, outbox relay, reaper."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.models import (
    Asset,
    JobStatus,
    LineageClosure,
    OutboxEvent,
    OutboxStatus,
    PipelineExecution,
    TenantEnforcement,
    WorkloadProcess,
    utc_now,
)
from app.processing.workload import Workload, WorkloadAborted, current_workload, supervised_run

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _execution(tenant_id: str, source_id: str | None = None, **values) -> str:
    with SessionLocal() as db:
        values.setdefault("parameters", {})
        row = PipelineExecution(tenant_id=tenant_id, source_asset_id=source_id, name="test", **values)
        db.add(row)
        db.commit()
        return row.id


@needs_ffmpeg
def test_real_video_pipeline_registers_outputs_and_lineage(admin, tmp_path: Path) -> None:
    from app.processing.pipeline import process_pipeline

    video = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=3",
                    "-pix_fmt", "yuv420p", str(video)], check=True, capture_output=True)
    source = admin.register("source.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"], parameters={
        "processed_clip_mode": "preview_3s", "frame_extraction_mode": "representative"})
    process_pipeline(execution_id)
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        assert execution.status == JobStatus.COMPLETED.value, execution.error_message
        derived = execution.result_summary["derived_asset_ids"]
        types = set(execution.result_summary["asset_types"])
        assert {"processed_clip", "extracted_frame", "thumbnail", "crop"} <= types
        descendants = db.scalar(select(func.count()).select_from(LineageClosure).where(LineageClosure.ancestor_id == source["id"]))
        assert descendants == len(derived)
        src = db.get(Asset, source["id"])
        assert src.preview_asset_id is not None
    preview = admin.client.get(f"/api/v1/assets/{source['id']}/preview", headers=admin.headers).json()
    assert preview["preview_asset_id"] == src.preview_asset_id


def test_cancellation_terminates_only_the_owning_process_group(admin, make_tenant) -> None:
    other = make_tenant()
    victim = _execution(admin.tenant_id, status="running")
    bystander = _execution(other.tenant_id, status="running")
    outcome: dict[str, object] = {}

    def run(name: str, tenant_id: str, execution_id: str, seconds: str) -> None:
        current_workload.set(Workload(tenant_id, execution_id))
        started = time.monotonic()
        try:
            result = supervised_run(["sleep", seconds], timeout=60)
            outcome[name] = ("completed", result.returncode, time.monotonic() - started)
        except WorkloadAborted as exc:
            outcome[name] = ("aborted", exc.reason, time.monotonic() - started)

    threads = [
        threading.Thread(target=run, args=("victim", admin.tenant_id, victim, "30")),
        threading.Thread(target=run, args=("bystander", other.tenant_id, bystander, "6")),
    ]
    for thread in threads:
        thread.start()
    time.sleep(1.0)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(WorkloadProcess)) == 2  # both registered
        db.get(PipelineExecution, victim).cancel_requested = True
        db.commit()
    for thread in threads:
        thread.join(timeout=20)
    assert outcome["victim"][0] == "aborted" and outcome["victim"][1] == "cancel_requested"
    assert outcome["victim"][2] < 5  # observed within one supervision interval, SIGTERM honoured
    assert outcome["bystander"][0] == "completed" and outcome["bystander"][1] == 0
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(WorkloadProcess)) == 0  # registry cleaned up


def test_tenant_suspension_aborts_running_work(admin, make_tenant) -> None:
    tenant = make_tenant()
    execution_id = _execution(tenant.tenant_id, status="running")
    result: dict[str, str] = {}

    def run() -> None:
        current_workload.set(Workload(tenant.tenant_id, execution_id))
        try:
            supervised_run(["sleep", "30"], timeout=60)
            result["state"] = "completed"
        except WorkloadAborted as exc:
            result["state"] = exc.reason

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.5)
    response = admin.client.post(f"/api/v1/admin/tenants/{tenant.tenant_id}/enforcement", headers=admin.headers,
                                 json={"action": "suspend", "reason": "runaway jobs"})
    assert response.status_code == 200 and response.json()["cancelled_executions"] == 1
    thread.join(timeout=20)
    assert result["state"] in {"tenant_suspended", "cancel_requested"}
    with SessionLocal() as db:
        assert db.get(TenantEnforcement, tenant.tenant_id).state == "suspended"


def test_outbox_relay_backs_off_and_dead_letters(admin, monkeypatch) -> None:
    from app.workers import dispatcher

    with SessionLocal() as db:
        db.add(OutboxEvent(tenant_id=admin.tenant_id, aggregate_type="pipeline_execution",
                           aggregate_id=_execution(admin.tenant_id), event_type="pipeline.queued", payload={}))
        db.commit()

    def broken(*_args, **_kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(dispatcher.process_media_pipeline, "apply_async", broken)
    monkeypatch.setattr(dispatcher.settings, "dispatcher_max_attempts", 2)
    assert dispatcher.dispatch_once() >= 1
    with SessionLocal() as db:
        event = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "pipeline.queued"))
        assert event.status == OutboxStatus.PENDING.value and event.attempts == 1
        event.next_attempt_at = utc_now()
        db.commit()
    dispatcher.dispatch_once()
    with SessionLocal() as db:
        event = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "pipeline.queued"))
        assert event.status == OutboxStatus.DEAD.value and "broker down" in event.last_error


def test_outbox_relay_publishes_once(admin, monkeypatch) -> None:
    from app.workers import dispatcher

    published: list[str] = []
    options: list[dict] = []

    def capture(args, queue, **kwargs):
        published.append(args[0])
        options.append({"queue": queue, **kwargs})

    monkeypatch.setattr(dispatcher.process_media_pipeline, "apply_async", capture)
    execution_id = _execution(admin.tenant_id)
    with SessionLocal() as db:
        db.add(OutboxEvent(tenant_id=admin.tenant_id, aggregate_type="pipeline_execution",
                           aggregate_id=execution_id, event_type="pipeline.queued", payload={}))
        db.commit()
    dispatcher.dispatch_once()
    dispatcher.dispatch_once()
    assert published == [execution_id]
    # each queue carries its own time budget (large media must not inherit the 3-hour default)
    assert options[0]["soft_time_limit"] > 0 and options[0]["time_limit"] > options[0]["soft_time_limit"]


def test_large_media_queue_gets_the_long_time_limit() -> None:
    from app.core.config import get_settings
    from app.workers.queues import LARGE_MEDIA_QUEUE, MEDIA_QUEUE
    from app.workers.tasks import time_limits_for

    settings = get_settings()
    assert time_limits_for(LARGE_MEDIA_QUEUE)["soft_time_limit"] == settings.task_large_soft_time_limit_seconds
    assert time_limits_for(MEDIA_QUEUE)["soft_time_limit"] == settings.task_soft_time_limit_seconds


def test_reaper_requeues_stale_running_executions(admin) -> None:
    from app.workers.maintenance import reap_stale_executions

    stale = _execution(admin.tenant_id, status="running", heartbeat_at=utc_now() - timedelta(minutes=30))
    fresh = _execution(admin.tenant_id, status="running", heartbeat_at=utc_now())
    assert reap_stale_executions() == 1
    with SessionLocal() as db:
        assert db.get(PipelineExecution, stale).status == JobStatus.RETRYING.value
        assert db.get(PipelineExecution, fresh).status == JobStatus.RUNNING.value
        assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.aggregate_id == stale)) == 1
