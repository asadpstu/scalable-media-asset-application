"""SQLAlchemy engine and request-scoped sessions."""
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings
from .observability import DB_POOL_CAPACITY, DB_POOL_CHECKED_OUT


class Base(DeclarativeBase):
    """Declarative base for all relational entities."""


def build_engine(database_url: str) -> Engine:
    """Build a bounded, health-checked connection pool."""
    settings = get_settings()
    backend_name = make_url(database_url).get_backend_name()
    common_options = {"pool_pre_ping": True, "pool_recycle": 1800}
    if backend_name == "sqlite":
        return create_engine(database_url, **common_options)
    return create_engine(
        database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        **common_options,
    )


settings = get_settings()
engine = build_engine(settings.database_url)

if make_url(settings.database_url).get_backend_name() != "sqlite":
    DB_POOL_CAPACITY.set(settings.db_pool_size + settings.db_max_overflow)

    @event.listens_for(engine, "checkout")
    def _connection_checkout(*_args) -> None:
        DB_POOL_CHECKED_OUT.inc()

    @event.listens_for(engine, "checkin")
    def _connection_checkin(*_args) -> None:
        DB_POOL_CHECKED_OUT.dec()

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
