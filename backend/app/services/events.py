"""Audit trail, transactional outbox and cache invalidation helpers."""
from __future__ import annotations

from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.context import request_id_var
from app.infra.cache import asset_key, get_cache
from app.models import AuditEvent, OutboxEvent


def audit(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None,
    details: dict[str, Any] | None = None,
    actor: str | None = None,
) -> None:
    payload = dict(details or {})
    request_id = request_id_var.get()
    if request_id:
        payload.setdefault("request_id", request_id)
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=payload,
        )
    )


def outbox(
    db: Session, tenant_id: str, aggregate_type: str, aggregate_id: str, event_type: str, payload: dict[str, Any]
) -> None:
    """Record integration intent in the caller's transaction (no dual writes)."""
    if aggregate_type == "asset":
        db.info.setdefault(_SEARCH_DIRTY, set()).add(tenant_id)
    db.add(
        OutboxEvent(
            tenant_id=tenant_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
        )
    )


def delivery_keys(tenant_id: str, asset_id: str) -> list[str]:
    return [asset_key(tenant_id, asset_id), f"preview:{tenant_id}:{asset_id}", f"download:{tenant_id}:{asset_id}"]


def invalidate_assets(tenant_id: str, asset_ids: list[str], *, lineage_changed: bool = False) -> None:
    """Drop per-asset cache entries; bump the tenant lineage generation if needed."""
    cache = get_cache()
    keys = [key for asset_id in dict.fromkeys(asset_ids) for key in delivery_keys(tenant_id, asset_id)]
    cache.delete(*keys)
    if lineage_changed:
        cache.bump_generation(f"lineage:{tenant_id}")
    cache.bump_generation(f"stats:{tenant_id}")


_SEARCH_DIRTY = "search_dirty_tenants"


@event.listens_for(Session, "after_commit")
def _bump_search_generations(session: Session) -> None:
    """Any committed asset change invalidates that tenant's cached search results.

    Hooked to commit rather than to each write path, so a new write path cannot
    forget it, and only after commit, so a concurrent search never caches the
    pre-commit state under the new generation.
    """
    tenants = session.info.pop(_SEARCH_DIRTY, None)
    if tenants:
        cache = get_cache()
        for tenant_id in tenants:
            cache.bump_generation(f"search:{tenant_id}")


@event.listens_for(Session, "after_rollback")
def _forget_search_generations(session: Session) -> None:
    session.info.pop(_SEARCH_DIRTY, None)
