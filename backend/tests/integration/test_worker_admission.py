"""Tenant worker concurrency under failure (real PostgreSQL; Redis deliberately unreachable).

The tenant cap is held as PostgreSQL session advisory locks (``workers.admission``).
These tests pin that the cap holds through Redis outages of any length, that a lost
or crashed holder frees exactly its own slot, that a holder which lost its session
stops instead of running on, and that duplicate deliveries are harmless.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid

import pytest
from celery.exceptions import Retry


@pytest.fixture()
def redis_down(monkeypatch):
    """Every Redis URL points at a closed port for the whole test."""
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(settings, "broker_url", "redis://127.0.0.1:1/0")


@pytest.fixture()
def fast_watchdog(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_slot_check_seconds", 0.1)


def _execution(tenant_id: str, limit: int | None = None) -> str:
    from app.db.session import SessionLocal
    from app.models import JobStatus, PipelineExecution, TenantQuota

    with SessionLocal() as db:
        if limit is not None:
            db.get(TenantQuota, tenant_id).max_concurrent_jobs = limit
        row = PipelineExecution(tenant_id=tenant_id, name="t", status=JobStatus.QUEUED.value, parameters={})
        db.add(row)
        db.commit()
        return row.id


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_cap_holds_with_redis_down_for_any_length(admin, redis_down, fast_watchdog) -> None:
    """Outage shorter and longer than any lease: there is no lease to expire."""
    from app.workers.admission import reserve

    with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as first:
        assert first.state == "held"
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as short_outage:
            assert short_outage.state == "full"
        time.sleep(1.0)  # ten watchdog checks: far longer than the old 120 s lease in check units
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as long_outage:
            assert long_outage.state == "full"
        assert not first.lost.is_set(), "a healthy holder must keep its slot"
    with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as after:
        assert after.state == "held", "the slot frees when its holder finishes"


def test_duplicate_delivery_never_touches_the_running_attempts_slot(admin, redis_down) -> None:
    from app.workers import tasks
    from app.workers.admission import reserve

    running = _execution(admin.tenant_id, limit=1)
    with reserve(running, admin.tenant_id, 1) as owner:
        assert owner.state == "held"
        tasks.process_media_pipeline(running)  # duplicate delivery: returns, counts no attempt
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as other:
            assert other.state == "full", "the running attempt's slot was released by a duplicate"
    from app.db.session import SessionLocal
    from app.models import PipelineExecution

    with SessionLocal() as db:
        assert (db.get(PipelineExecution, running).attempts or 0) == 0


def test_lost_session_is_detected_and_the_attempt_stops(admin, fast_watchdog) -> None:
    """The holder's session disappears (DB restart, partition, kill): it must stop, not run on."""
    from app.db.session import SessionLocal, engine
    from app.models import PipelineExecution
    from app.processing.tracking import check_cancel
    from app.processing.workload import ReservationLost, abort_reason
    from app.workers.admission import reserve

    execution_id = _execution(admin.tenant_id, limit=1)
    with reserve(execution_id, admin.tenant_id, 1) as owner:
        assert owner.state == "held"
        with engine.connect() as admin_conn:
            admin_conn.exec_driver_sql("SELECT pg_terminate_backend(%s)", (owner.backend_pid,))
        assert _wait_for(owner.lost.is_set, 3), "ownership loss must be detected"
        assert abort_reason(execution_id) == "reservation_lost"  # FFmpeg groups get terminated
        with SessionLocal() as db, pytest.raises(ReservationLost):
            check_cancel(db, db.get(PipelineExecution, execution_id))  # stage checkpoints stop
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as newcomer:
            assert newcomer.state == "held", "the freed slot goes to exactly one newcomer"
            with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as third:
                assert third.state == "full"


def test_lost_reservation_requeues_instead_of_cancelling(admin, fast_watchdog, monkeypatch) -> None:
    from app.db.session import SessionLocal, engine
    from app.models import JobStatus, PipelineExecution
    from app.workers import tasks

    execution_id = _execution(admin.tenant_id, limit=1)
    seen_pid: list[int] = []

    def long_job(execution: str) -> None:
        from app.processing.tracking import check_cancel
        from app.processing.workload import reservation_lost

        with engine.connect() as probe:  # the session holding this tenant's only slot
            pid = probe.exec_driver_sql(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted AND "
                "((classid::bigint << 32) | objid::bigint) = smas_tenant_slot_key(%s, 0)",
                (admin.tenant_id,)).scalar_one()
        seen_pid.append(pid)
        with engine.connect() as admin_conn:
            admin_conn.exec_driver_sql("SELECT pg_terminate_backend(%s)", (pid,))
        with SessionLocal() as db:
            row = db.get(PipelineExecution, execution)
            assert _wait_for(lambda: reservation_lost(execution), 3)
            check_cancel(db, row)

    monkeypatch.setattr(tasks, "run_locked", long_job)
    with pytest.raises(Retry):
        tasks.process_media_pipeline(execution_id)
    with SessionLocal() as db:
        assert db.get(PipelineExecution, execution_id).status != JobStatus.CANCELLED.value


def test_crashed_worker_frees_its_slot_immediately(admin) -> None:
    """A real worker process holding a slot is SIGKILLed: its session, and slot, go with it."""
    from app.workers.admission import reserve

    script = textwrap.dedent(f"""
        import sys, time
        from app.workers.admission import reserve
        with reserve("{uuid.uuid4()}", "{admin.tenant_id}", 1) as r:
            print(r.state, flush=True)
            time.sleep(60)
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True,
                            env={**os.environ}, cwd=os.getcwd())
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as blocked:
            assert blocked.state == "full"
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(5)

        def freed() -> bool:
            with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as probe:
                return probe.state == "held"

        assert _wait_for(freed, 10), "a crashed worker's slot must free without waiting for a lease"
    finally:
        if proc.poll() is None:
            proc.kill()


def test_cancellation_with_redis_down_releases_the_slot(admin, redis_down, monkeypatch) -> None:
    from app.db.session import SessionLocal
    from app.models import JobStatus, PipelineExecution
    from app.processing.errors import PipelineCancelled
    from app.workers import tasks
    from app.workers.admission import reserve

    execution_id = _execution(admin.tenant_id, limit=1)

    def cancelled(execution: str) -> None:
        with SessionLocal() as db:
            row = db.get(PipelineExecution, execution)
            row.status = JobStatus.CANCELLED.value
            db.commit()
        raise PipelineCancelled("cancel requested")

    monkeypatch.setattr(tasks, "run_locked", cancelled)
    tasks.process_media_pipeline(execution_id)
    with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as after:
        assert after.state == "held", "a cancelled attempt must release its slot"


def test_release_only_frees_the_callers_own_slot(admin) -> None:
    from app.db.session import engine
    from app.workers.admission import reserve

    def held_slots() -> int:
        with engine.connect() as probe:
            return int(probe.exec_driver_sql(
                "SELECT count(*) FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted AND "
                "((l.classid::bigint << 32) | l.objid::bigint) IN "
                "(SELECT smas_tenant_slot_key(%s, s) FROM generate_series(0, 1) s)", (admin.tenant_id,)).scalar())

    with reserve(str(uuid.uuid4()), admin.tenant_id, 2) as a:
        with reserve(str(uuid.uuid4()), admin.tenant_id, 2) as b:
            assert a.state == b.state == "held" and a.slot_key != b.slot_key
            assert held_slots() == 2
        assert held_slots() == 1, "releasing B must not release A"
    assert held_slots() == 0


def test_two_tenants_do_not_share_capacity(admin, make_tenant) -> None:
    from app.workers.admission import reserve

    other = make_tenant()
    with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as a1, reserve(str(uuid.uuid4()), other.tenant_id, 1) as b1:
        assert a1.state == "held" and b1.state == "held"
        with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as a2, \
                reserve(str(uuid.uuid4()), other.tenant_id, 1) as b2:
            assert a2.state == "full" and b2.state == "full"


@pytest.mark.parametrize("limit", [1, 3])
def test_cap_holds_under_concurrent_admission(admin, redis_down, limit: int) -> None:
    """24 workers race for a tenant's slots; never more than ``limit`` run at once."""
    from app.workers.admission import reserve

    running = 0
    peak = 0
    lock = threading.Lock()
    ran = []

    def worker() -> None:
        nonlocal running, peak
        for _ in range(200):
            with reserve(str(uuid.uuid4()), admin.tenant_id, limit) as r:
                if r.state != "held":
                    time.sleep(0.005)
                    continue
                with lock:
                    running += 1
                    peak = max(peak, running)
                time.sleep(0.02)
                with lock:
                    running -= 1
                ran.append(1)
                return

    threads = [threading.Thread(target=worker) for _ in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak <= limit, f"{peak} jobs ran at once against a cap of {limit}"
    assert len(ran) == 24, "every job eventually ran"


def test_attempt_labels_do_not_leak_into_pooled_connections(admin) -> None:
    from app.db.session import engine
    from app.workers.admission import reserve

    with reserve(str(uuid.uuid4()), admin.tenant_id, 1) as held:
        assert held.state == "held"
    with engine.connect() as probe:
        leaked = probe.exec_driver_sql(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE 'smas-attempt:%%'").scalar()
    assert leaked == 0
