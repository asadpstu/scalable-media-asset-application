"""Scoped workload control: process-group registry and safe termination.

Every FFmpeg/FFprobe subprocess runs in its own session (``start_new_session``)
so its PGID equals its PID and contains only that command and its children.
The PGID is registered in ``workload_processes`` with the owning tenant and
execution. Termination is therefore *scoped by construction*:

* it never matches processes by name (no ``pkill ffmpeg``),
* it only signals process groups this worker created for the offending
  tenant's executions on this host,
* it escalates SIGTERM → (grace) → SIGKILL, and
* it is audited by the caller (enforcement service) and visible as job events.

The worker's own supervision loop polls the durable cancellation/enforcement
state every ``POLL_SECONDS`` while a command runs, which bounds the time from
an operator's "suspend tenant" action to process termination.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.metrics import TENANT_ENFORCEMENT_ACTIONS
from app.db.session import SessionLocal
from app.models import PipelineExecution, TenantEnforcement, WorkloadProcess
from app.models.tenancy import EnforcementState

logger = get_logger(__name__)
POLL_SECONDS = 2.0
HOST = socket.gethostname()


@dataclass(frozen=True)
class Workload:
    tenant_id: str
    execution_id: str


current_workload: ContextVar[Workload | None] = ContextVar("current_workload", default=None)


class WorkloadAborted(RuntimeError):
    """The owning execution was cancelled or its tenant suspended."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ReservationLost(WorkloadAborted):
    """This attempt no longer holds its execution lock and tenant slot: stop and re-queue."""

    def __init__(self, reason: str = "reservation_lost") -> None:
        super().__init__(reason)


# Executions in this process whose reservation watchdog saw the lock session disappear.
_LOST: set[str] = set()
_LOST_LOCK = threading.Lock()


def mark_reservation_lost(execution_id: str) -> None:
    with _LOST_LOCK:
        _LOST.add(execution_id)


def clear_reservation_lost(execution_id: str) -> None:
    with _LOST_LOCK:
        _LOST.discard(execution_id)


def reservation_lost(execution_id: str) -> bool:
    with _LOST_LOCK:
        return execution_id in _LOST


def abort_reason(execution_id: str) -> str | None:
    """Return why a running execution must stop, or ``None`` to continue."""
    if reservation_lost(execution_id):
        return "reservation_lost"  # checked first: needs no database
    with SessionLocal() as db:
        row = db.execute(
            select(PipelineExecution.cancel_requested, TenantEnforcement.state)
            .select_from(PipelineExecution)
            .outerjoin(TenantEnforcement, TenantEnforcement.tenant_id == PipelineExecution.tenant_id)
            .where(PipelineExecution.id == execution_id)
        ).first()
    if row is None:
        return "execution_deleted"
    cancel_requested, state = row
    if state == EnforcementState.SUSPENDED.value:
        return "tenant_suspended"
    if cancel_requested:
        return "cancel_requested"
    return None


def terminate_process_group(pgid: int, grace_seconds: float | None = None,
                            process: subprocess.Popen | None = None) -> str:
    """SIGTERM a process group, then SIGKILL after the grace period.

    When the caller owns the group leader (``process``), it is reaped while
    waiting: an unreaped zombie leader keeps the group id alive and would
    otherwise make every termination wait out the whole grace period.
    """
    grace = get_settings().termination_grace_seconds if grace_seconds is None else grace_seconds
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return "already_exited"
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if process is not None:
            process.poll()  # reap the leader as soon as it exits
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return "terminated"
        except PermissionError:  # pgid reused by another user's process
            return "terminated"
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
        return "killed"
    except ProcessLookupError:
        return "terminated"


def _register(workload: Workload, pgid: int, command: str) -> str | None:
    try:
        with SessionLocal() as db:
            row = WorkloadProcess(
                tenant_id=workload.tenant_id, execution_id=workload.execution_id, host=HOST, pgid=pgid, command=command
            )
            db.add(row)
            db.commit()
            return row.id
    except Exception:  # registry is observability, never a reason to fail processing
        logger.warning("workload registration failed", exc_info=True)
        return None


def _unregister(row_id: str | None) -> None:
    if row_id is None:
        return
    try:
        with SessionLocal() as db:
            db.execute(delete(WorkloadProcess).where(WorkloadProcess.id == row_id))
            db.commit()
    except Exception:
        logger.warning("workload unregistration failed", exc_info=True)


def supervised_run(command: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run ``command`` in its own process group under supervision.

    Returns the completed process (any exit code). Raises ``WorkloadAborted``
    when cancellation/enforcement is observed and ``subprocess.TimeoutExpired``
    on timeout; in both cases the whole process group has been terminated.
    """
    workload = current_workload.get()
    process = subprocess.Popen(  # noqa: S603 - argv list, never a shell
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    pgid = process.pid
    row_id = _register(workload, pgid, os.path.basename(command[0])) if workload else None
    started = time.monotonic()
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    try:
        while True:
            try:
                out, err = process.communicate(timeout=POLL_SECONDS)
                stdout_parts.append(out or "")
                stderr_parts.append(err or "")
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() - started > timeout:
                    terminate_process_group(pgid, process=process)
                    process.communicate()
                    raise subprocess.TimeoutExpired(command, timeout) from None
                if workload is not None:
                    reason = abort_reason(workload.execution_id)
                    if reason is not None:
                        outcome = terminate_process_group(pgid, process=process)
                        process.communicate()
                        TENANT_ENFORCEMENT_ACTIONS.labels(f"process_{outcome}").inc()
                        logger.warning(
                            "terminated media process group",
                            extra={"pgid": pgid, "reason": reason, "outcome": outcome, "command": command[0]},
                        )
                        raise (ReservationLost() if reason == "reservation_lost" else WorkloadAborted(reason)) from None
    finally:
        if process.poll() is None:  # defensive: never leak a running group
            terminate_process_group(pgid, grace_seconds=1, process=process)
        _unregister(row_id)
    return subprocess.CompletedProcess(command, process.returncode, "".join(stdout_parts), "".join(stderr_parts))


def terminate_registered(tenant_id: str, execution_ids: list[str] | None = None) -> int:
    """Terminate this host's registered process groups for one tenant.

    Used by the worker-side enforcement sweep; signals only PGIDs recorded for
    the tenant on *this* host.
    """
    with SessionLocal() as db:
        query = select(WorkloadProcess).where(WorkloadProcess.tenant_id == tenant_id, WorkloadProcess.host == HOST)
        if execution_ids:
            query = query.where(WorkloadProcess.execution_id.in_(execution_ids))
        rows = list(db.scalars(query))
    count = 0
    for row in rows:
        outcome = terminate_process_group(row.pgid)
        TENANT_ENFORCEMENT_ACTIONS.labels(f"process_{outcome}").inc()
        count += 1
    return count
