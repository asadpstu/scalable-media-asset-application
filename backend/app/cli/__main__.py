"""Operations CLI.

Commands
  preflight                      validate metadata, routes, OpenAPI and FFmpeg
  bootstrap                      ensure bucket/index exist; re-index the catalog
  export-openapi [path]          write the OpenAPI document (default: openapi.json)
  rebuild-closure [tenant_id]    recompute lineage closure from edges (all tenants if omitted)
  verify-closure  [tenant_id]    compare stored closure with a recomputation
  reconcile-usage [tenant_id]    recompute tenant storage counters from assets/uploads
  replay-outbox                  move dead outbox events back to pending
"""
from __future__ import annotations

import json
import sys
import time

from sqlalchemy import select, update

from app.core.logging import configure_logging


def _tenants(db, tenant_id: str | None) -> list[str]:
    from app.models import Tenant

    return [tenant_id] if tenant_id else list(db.scalars(select(Tenant.id)))


def bootstrap() -> None:
    from app.db.session import SessionLocal
    from app.infra.search import get_search
    from app.infra.storage import get_storage
    from app.models import Asset

    storage, search = get_storage("worker"), get_search()
    for attempt in range(1, 41):
        try:
            storage.ensure_bucket()
            if search.enabled:
                search.ensure_index()
            break
        except Exception as exc:
            if attempt == 40:
                raise RuntimeError("Initialization dependencies did not become ready") from exc
            time.sleep(2)
    if not search.enabled:
        return
    with SessionLocal() as db:
        last_id = ""
        while True:  # keyset batches: bounded memory for large catalogs
            batch = list(db.scalars(select(Asset).where(Asset.status != "deleted", Asset.id > last_id).order_by(Asset.id).limit(1000)))
            if not batch:
                break
            search.bulk_index(batch)
            last_id = batch[-1].id
    print("[bootstrap] storage bucket and search index ready")


def main(argv: list[str]) -> int:
    configure_logging("media-cli")
    if not argv:
        print(__doc__)
        return 2
    command, args = argv[0], argv[1:]
    if command == "preflight":
        from .preflight import main as run

        run()
        return 0
    if command == "bootstrap":
        bootstrap()
        return 0
    if command == "export-openapi":
        from app.main import app

        path = args[0] if args else "openapi.json"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(app.openapi(), handle, indent=2, sort_keys=True)
        print(f"[openapi] wrote {path}")
        return 0

    from app.db.session import SessionLocal
    from app.services import lineage, tenancy

    tenant_arg = args[0] if args else None
    with SessionLocal() as db:
        if command == "rebuild-closure":
            for tenant in _tenants(db, tenant_arg):
                rows = lineage.rebuild_closure(db, tenant)
                db.commit()
                print(f"[closure] tenant={tenant} rows={rows}")
            return 0
        if command == "verify-closure":
            ok = True
            for tenant in _tenants(db, tenant_arg):
                report = lineage.verify_closure(db, tenant)
                ok &= report["missing"] == report["extra"] == report["wrong_depth"] == 0
                print(f"[closure] tenant={tenant} {report}")
            return 0 if ok else 1
        if command == "reconcile-usage":
            for tenant in _tenants(db, tenant_arg):
                value = tenancy.reconcile_usage(db, tenant)
                db.commit()
                print(f"[usage] tenant={tenant} storage_bytes={value}")
            return 0
        if command == "replay-outbox":
            from app.models import OutboxEvent, OutboxStatus, utc_now

            result = db.execute(
                update(OutboxEvent)
                .where(OutboxEvent.status == OutboxStatus.DEAD.value)
                .values(status=OutboxStatus.PENDING.value, attempts=0, next_attempt_at=utc_now())
            )
            db.commit()
            print(f"[outbox] replayed {result.rowcount} events")
            return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
