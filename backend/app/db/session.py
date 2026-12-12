"""Engine, bounded connection pool, session factory and transaction helpers."""
from __future__ import annotations

import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.metrics import (
    DB_POOL_CAPACITY,
    DB_POOL_CHECKED_OUT,
    DB_QUERY_LATENCY,
    DB_SLOW_QUERIES,
)

SLOW_QUERY_SECONDS = 0.5


def _operation(statement: str) -> str:
    head = statement.lstrip().split(None, 1)
    return head[0].upper() if head else "OTHER"


def build_engine(database_url: str | None = None) -> Engine:
    settings = get_settings()
    url = database_url or settings.database_url
    backend = make_url(url).get_backend_name()
    if backend == "sqlite":
        return create_engine(url, pool_pre_ping=True)

    connect_args: dict[str, object] = {"application_name": settings.service_name}
    if not settings.db_transaction_pooler:
        # Direct connections set the guards per session. Behind PgBouncer the same
        # values are database defaults (migration 0007): startup options cannot pass.
        connect_args["options"] = (
            f"-c statement_timeout={settings.db_statement_timeout_ms} "
            "-c idle_in_transaction_session_timeout=30000 "
            "-c lock_timeout=3000"
        )

    engine = create_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        # Behind PgBouncer the pre-ping is a round trip per checkout to a local pooler that
        # keeps its client connections open; a dead connection is caught on use instead, and
        # SQLAlchemy then invalidates the whole pool, so at most one request per process fails.
        pool_pre_ping=not settings.db_transaction_pooler,
        pool_recycle=1800,
        connect_args=connect_args,
    )
    DB_POOL_CAPACITY.set(settings.db_pool_size + settings.db_max_overflow)

    @event.listens_for(engine, "checkout")
    def _checkout(*_args) -> None:
        DB_POOL_CHECKED_OUT.inc()

    @event.listens_for(engine, "checkin")
    def _checkin(*_args) -> None:
        DB_POOL_CHECKED_OUT.dec()

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, _cursor, _statement, _params, _context, _many) -> None:
        conn.info.setdefault("query_start", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, _cursor, statement, _params, _context, _many) -> None:
        started = conn.info["query_start"].pop()
        elapsed = time.perf_counter() - started
        operation = _operation(statement)
        DB_QUERY_LATENCY.labels(operation).observe(elapsed)
        if elapsed > SLOW_QUERY_SECONDS:
            DB_SLOW_QUERIES.labels(operation).inc()

    return engine


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: one session per request, always closed."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Unit of work for workers/CLI: commit on success, roll back on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def is_postgres(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def set_local_statement_timeout(db: Session, milliseconds: int) -> None:
    """Tighten the timeout for one transaction (e.g. lineage traversals)."""
    if is_postgres(db):
        db.execute(text(f"SET LOCAL statement_timeout = {int(milliseconds)}"))
