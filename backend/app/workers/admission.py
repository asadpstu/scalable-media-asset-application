"""Tenant worker concurrency, with PostgreSQL as the single source of truth.

Why not Redis leases: a lease that expires while its job still runs (for example
during a Redis outage longer than the lease) silently frees a slot, and the
worker cannot tell. Here a slot is a PostgreSQL *session* advisory lock held on
the same direct connection as the execution lock:

* **Ownership is explicit.** A slot belongs to one database session; each attempt
  labels its session ``smas-attempt:<token>`` so ``pg_locks`` / ``pg_stat_activity``
  show exactly who holds what. Only the holding session can release its lock.
* **No expiry under a running job.** The lock lasts as long as the session, so a
  slow job never loses it, and a crashed worker's slot is freed when its
  connection closes.
* **Loss is detected, not ignored.** A watchdog re-checks every
  ``WORKER_SLOT_CHECK_SECONDS`` that the session still holds both locks. If the
  session is gone (database restart, network partition, administrator kill), the
  attempt is marked lost: running FFmpeg groups are terminated at the next
  supervision poll and stage checkpoints raise ``ReservationLost``, so the job is
  re-queued instead of continuing without a reservation. The overlap with a job
  admitted in its place is therefore bounded by the check interval.
* **Redis is not involved**, so a Redis outage of any length cannot loosen the cap.
"""
from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.metrics import SLOT_ADMISSIONS
from app.processing.tracking import advisory_lock_key, lock_connection
from app.processing.workload import clear_reservation_lost, mark_reservation_lost

logger = get_logger(__name__)


@dataclass
class Reservation:
    """The outcome of one admission attempt."""

    state: str  # "held" | "duplicate" (another worker runs this execution) | "full" (tenant at its cap)
    token: str
    slot_key: int | None = None
    backend_pid: int | None = None
    lost: threading.Event = field(default_factory=threading.Event)


def _holds(connection, keys: list[int]) -> bool:
    rows = connection.exec_driver_sql(
        "SELECT classid::bigint, objid::bigint FROM pg_locks "
        "WHERE pid = pg_backend_pid() AND locktype = 'advisory' AND granted AND objsubid = 1"
    ).all()
    held = {((int(c) << 32) | int(o)) for c, o in rows}
    return all((k & 0xFFFFFFFFFFFFFFFF) in held for k in keys)


@contextmanager
def reserve(execution_id: str, tenant_id: str, limit: int) -> Iterator[Reservation]:
    """Take the execution lock, then one of the tenant's ``limit`` slots, and keep them verified.

    The execution lock comes first, so a duplicate Celery delivery returns without
    touching any slot (and can never release the running attempt's slot).
    """
    settings = get_settings()
    token = uuid.uuid4().hex
    connection = lock_connection()
    reservation = Reservation(state="full", token=token)
    exec_key = advisory_lock_key(execution_id)
    taken: list[int] = []
    stop = threading.Event()
    watchdog: threading.Thread | None = None
    try:
        connection.exec_driver_sql("SELECT set_config('application_name', %s, false)", (f"smas-attempt:{token}",))
        reservation.backend_pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        if not connection.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (exec_key,)).scalar():
            reservation.state = "duplicate"
            yield reservation
            return
        taken.append(exec_key)
        slot = connection.exec_driver_sql("SELECT smas_try_tenant_slot(%s, %s)", (tenant_id, limit)).scalar()
        if slot is None:
            SLOT_ADMISSIONS.labels("deferred").inc()
            reservation.state = "full"
            yield reservation
            return
        taken.append(int(slot))
        reservation.state, reservation.slot_key = "held", int(slot)
        clear_reservation_lost(execution_id)  # a fresh attempt starts with a valid reservation
        SLOT_ADMISSIONS.labels("granted").inc()

        def watch() -> None:
            while not stop.wait(settings.worker_slot_check_seconds):
                try:
                    ok = _holds(connection, taken)
                except Exception:
                    ok = False
                if not ok:
                    reservation.lost.set()
                    mark_reservation_lost(execution_id)
                    SLOT_ADMISSIONS.labels("lost").inc()
                    logger.error("worker reservation lost; stopping the attempt",
                                 extra={"execution_id": execution_id, "attempt_token": token})
                    return

        watchdog = threading.Thread(target=watch, name=f"slot-watch-{execution_id[:8]}", daemon=True)
        watchdog.start()
        yield reservation
    finally:
        stop.set()
        if watchdog is not None:
            watchdog.join(timeout=5)
        for key in reversed(taken):
            try:  # pg_advisory_unlock releases only this session's own lock
                connection.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (key,))
            except Exception:
                break  # the session is gone, and with it every lock it held
        try:  # pooled connection: do not leak this attempt's label to the next user
            connection.exec_driver_sql("RESET application_name")
        except Exception:
            pass
        try:
            connection.close()
        except Exception:
            pass
