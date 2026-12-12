"""Operations CLI.

Commands
  preflight                      validate metadata, routes, OpenAPI and FFmpeg
  bootstrap                      ensure bucket/index exist; re-index the catalog
  export-openapi [path]          write the OpenAPI document (default: openapi.json)
  rebuild-closure [tenant_id]    recompute lineage closure from edges (all tenants if omitted)
  verify-closure  [tenant_id]    compare stored closure with a recomputation
  reconcile-usage [tenant_id]    recompute tenant storage counters from assets/uploads
  replay-outbox                  move dead outbox events back to pending
  verify-integrity [options]     hash unchecked assets' stored bytes (resumable; see --help)
  supply-chain <check> <file>    release gates: check-manifests | check-vulns | check-sbom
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
    from app.infra.search import BulkIndexItemErrors, get_search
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
    refused: list[str] = []
    with SessionLocal() as db:
        last_id = ""
        while True:  # keyset batches: bounded memory for large catalogs
            batch = list(db.scalars(select(Asset).where(Asset.status != "deleted", Asset.id > last_id).order_by(Asset.id).limit(1000)))
            if not batch:
                break
            try:
                search.bulk_index(batch)
            except BulkIndexItemErrors as exc:
                # The rest of the batch is indexed. Search is a projection of PostgreSQL, so a
                # refused document is reported rather than keeping the whole API from starting.
                refused.extend(exc.asset_ids)
                print(f"[bootstrap] search refused {len(exc.asset_ids)} document(s) ({', '.join(exc.error_types)})", file=sys.stderr)
            last_id = batch[-1].id
    if refused:
        print(f"[bootstrap] {len(refused)} asset(s) not searchable, first ids: {', '.join(refused[:10])}", file=sys.stderr)
    print("[bootstrap] storage bucket and search index ready")


def verify_integrity(args: list[str]) -> int:
    """Exit 0: nothing needs attention; 1: quarantined assets need a person; 3: transient leftovers."""
    import argparse

    from app.services.integrity_audit import verify_unchecked_assets

    parser = argparse.ArgumentParser(prog="python -m app.cli verify-integrity",
                                     description="Verify stored bytes of assets the server never checked.")
    parser.add_argument("--tenant", help="only this tenant's assets")
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--limit", type=int, help="stop after examining this many assets")
    parser.add_argument("--max-attempts", type=int, default=3, help="storage attempts per asset")
    parser.add_argument("--dry-run", action="store_true", help="read and compare, write nothing")
    parser.add_argument("--report", help="write the final JSON report to this path")
    options = parser.parse_args(args)

    def progress(report) -> None:
        print(f"[integrity] examined={report.examined} verified={report.verified} baselined={report.baselined} "
              f"mismatched={report.mismatched} missing={report.missing} transient={report.transient}", flush=True)

    report = verify_unchecked_assets(tenant_id=options.tenant, batch_size=options.batch_size, limit=options.limit,
                                     dry_run=options.dry_run, max_attempts=options.max_attempts, progress=progress)
    body = json.dumps(report.as_dict(), indent=2)
    if options.report:
        with open(options.report, "w", encoding="utf-8") as handle:
            handle.write(body + "\n")
    print(body)
    if report.manual_investigation:
        return 1
    return 3 if report.transient else 0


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
    if command == "supply-chain":
        from .supply_chain import main as supply_chain

        return supply_chain(args)
    if command == "verify-integrity":
        return verify_integrity(args)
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
