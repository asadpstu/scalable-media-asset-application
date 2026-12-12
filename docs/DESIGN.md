# Scalable Media Asset Server: design

A service that stores media assets from 1 KB thumbnails to 10 GB raw videos, records every transformation that turns one asset into another, and answers "what was this made from?" and "what was made from this?" quickly, for many teams sharing one deployment. This page is the summary; each section links to the detailed document.

## 1. Architecture

![Architecture](architecture.png)

*Source: [architecture.svg](architecture.svg), drawn by `scripts/draw-architecture.py`.*

**Approach.** A modular monolith on PostgreSQL and S3. PostgreSQL holds all metadata and lineage, and it is the only source of truth. Object bytes move directly between clients, workers and S3, never through the API. Every side effect outside PostgreSQL (search indexing, job dispatch) leaves through a transactional outbox. So a success response always means the asset is durably registered, and a crash can delay downstream work but never lose it.

**Key decisions and their trade-offs**

| Decision | Why | Cost accepted |
|---|---|---|
| Lineage in PostgreSQL as a closure table, not a graph database | Registration and lineage commit in one transaction, so lineage never lags behind assets; one store to run and back up | Each new link writes one row per (ancestor, descendant) pair. Measured cheap at our depths (a pipeline is 3–5 steps) |
| Presigned S3 URLs for large objects; the API serves small objects itself | API threads never stream video; S3 serves Range requests natively | A short-lived URL can be shared until it expires (15 min) |
| Transactional outbox for every downstream effect | Durable before success; at-least-once delivery, made idempotent by per-run locks | A few hundred milliseconds of extra latency before work starts |
| Modular monolith, separately scaled process types | One codebase and one transaction boundary; API, dispatcher and workers still scale independently | Module boundaries are enforced by lint rules, not by the network |

Detail: [ARCHITECTURE.md](ARCHITECTURE.md), [DESIGN_DECISIONS.md](DESIGN_DECISIONS.md).

## 2. Key endpoints

All under `/api/v1`, tenant-scoped by the caller's token. Errors are RFC 9457 problem responses with a stable `code`.

| # | Endpoint | Purpose |
|---|---|---|
| 1 | `POST /uploads` | Start a multipart upload (1 KB – 10 GB); returns part size and presigned part URLs |
| 2 | `POST /uploads/{id}/complete` | Verify parts and stored size, then register the asset (and optional processing run) in one transaction |
| 3 | `POST /assets` | Register an object already in S3: type, metadata, bucket, key, version (idempotent) |
| 4 | `GET /assets/{id}` | Asset metadata by UUID (cached, invalidated on write) |
| 5 | `POST /assets/search` | Filter by type, status and metadata, full-text search, keyset pagination |
| 6 | `POST /transformations` | Record inputs → transformation (type, version, parameters, code version) → outputs |
| 7 | `GET /assets/{id}/ancestors` · `/descendants` · `/lineage` | Traverse lineage either way, paged, or as a bounded graph for display |
| 8 | `GET /assets/{id}/download` | Delivery decision: CDN URL, presigned S3 URL, or a proxied stream with Range support |

Full surface (54 operations), conventions and examples: [API.md](API.md).

## 3. Data model

| Table | Holds | Key columns and indexes |
|---|---|---|
| `assets` | One row per stored object | `id` (UUID), `tenant_id`, `asset_type`, `bucket` / `object_key` / `object_version`, `size_bytes`, `checksum_sha256`, `status`, `metadata` (`jsonb`, GIN index); `(tenant_id, created_at, id)` for keyset browsing |
| `transformations` | One row per operation, as a reproducibility record | `type`, `version`, `parameters` (`jsonb`), `code_version`, `container_image`, `pipeline_execution_id` |
| `transformation_inputs` / `_outputs` | Direct edges (many-to-many) | `(transformation_id, asset_id, role)`; `UNIQUE(outputs.asset_id)`: an asset has at most one producer |
| `lineage_closure` | Every reachable (ancestor, descendant) pair | `ancestor_id`, `descendant_id`, `min_depth`, `tenant_id`; indexes `(ancestor_id, min_depth, descendant_id)` and `(descendant_id, min_depth, ancestor_id)` |
| `tenants` (+ `tenant_quotas`, `tenant_enforcement`) | Isolation and fair use | rate, burst, in-flight and job quotas; `normal` / `throttled` / `suspended` |

**Both directions are the same query.** Lineage reads rely on the **ancestor-descendant duality**: each closure row is one (ancestor, descendant) pair, so the descendants of X and the ancestors of X are the same rows read from opposite columns, each one index range scan. Descendants of an asset, nearest first, one page:

```sql
SELECT a.*, c.min_depth
FROM lineage_closure c
JOIN assets a ON a.id = c.descendant_id
WHERE c.tenant_id = :tenant AND c.ancestor_id = :asset_id
  AND c.min_depth <= :max_depth AND a.status <> 'deleted'
  AND (c.min_depth, c.descendant_id) > (:cursor_depth, :cursor_id)   -- keyset cursor
ORDER BY c.min_depth, c.descendant_id
LIMIT :page_size + 1;
```

Ancestors swap `ancestor_id` and `descendant_id`. Measured: 0.1–2 ms even for 40,000 descendants, 30–50× faster than a recursive CTE. Writes take a per-tenant advisory lock, reject cycles, and insert edges and closure rows in the same transaction, so a lineage query always reflects every registered transformation. Detail: [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

## 4. Scale, delivery and isolation

**Request path for 10K req/s.** Stateless API replicas behind a least-connection gateway scale horizontally. Caching happens in three layers:
- a CDN for public assets, on immutable versioned URLs, so nothing needs purging;
- Redis plus a 5-second in-process cache for metadata and lineage, cleared after each commit; lineage uses a per-tenant generation counter, so a stale graph is never served;
- PostgreSQL behind PgBouncer in transaction mode, so connections stay bounded however many replicas run.

S3's 50–200 ms never sits on the metadata path: the API only signs URLs.

**Serving by size.**
- Public assets of CDN-served types, up to 256 MiB: the CDN, when one is configured.
- Anything else up to 5 MiB: streamed by the API, authorized on every request, with Range support.
- Everything larger: a presigned S3 URL (15 min, shorter for restricted assets), so S3 serves the bytes and the Range requests.
- Uploads: up to 10,000 parts of 8–64 MiB, sent in parallel straight to S3 and resumable after a reload. The stored size is checked before the asset is registered.

**Noisy neighbours.** Each tenant gets:
- a token-bucket rate limit;
- an in-flight request cap;
- a concurrent-job quota.

Sources over 2 GiB go to a separate worker queue. Repeated violations escalate a tenant from normal to throttled to suspended. Suspension stops that tenant's running jobs by signalling only its own FFmpeg process groups (SIGTERM, then SIGKILL), never by process name. Other tenants' jobs on the same worker keep running (integration-tested).

**Graceful degradation.**
- Search falls back to PostgreSQL.
- A cache outage sends reads to the database.
- A storage circuit breaker fails fast.
- Readiness turns unhealthy only when PostgreSQL is down.

**Measured honestly.** On one laptop running the whole stack and the load generator, the API sustained 300 req/s with p99 70 ms and no errors. Successful throughput peaked at about 1,170 req/s, with load shedding (deliberate 503s) above that. 10K req/s needs real hardware: the design scales out, but that has not been demonstrated. Detail: [SCALABILITY.md](SCALABILITY.md).

## 5. Operations

**Metrics and alerts.** SLOs are 99.9% non-5xx responses over 30 days and p99 under 250 ms for metadata reads. Both are Prometheus recording rules with multi-window burn-rate alerts (14.4× fast, 6× slow). Every process exposes metrics. Grafana dashboards and runbooks cover:
- errors and latency;
- load shedding;
- dependency health;
- database pool pressure;
- outbox lag;
- pipelines;
- per-tenant enforcement.

Detail: [OBSERVABILITY.md](OBSERVABILITY.md).

**Failures, measured under live traffic** (no accepted job lost or duplicated):

| Fault | Recovery time |
|---|---|
| PostgreSQL stopped | 10.9 s |
| PgBouncer restarted | 1.0 s |
| Redis broker stopped | 0.1 s |
| Redis cache stopped | 0.5 s |

An S3 outage is handled by design: the circuit breaker fails fast, uploads resume, and versioned keys mean no catalogued bytes are lost. It has not been exercised yet. Detail: [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

**Deploy and roll back.**
- Images are pinned by digest and verified (signature, SBOM, provenance) before rollout.
- Migrations are expand/contract, so old and new versions share a schema.
- Rolling updates are gated on readiness, with a 60 s worker drain.
- Rollback is one command: redeploy the previous digest, or `kubectl rollout undo`. No database downgrade is needed.

Detail: [DEPLOYMENT.md](DEPLOYMENT.md).

## 6. Key screens

The console is a React app (Verdana throughout), fed only by the API. Detail: [FRONTEND.md](FRONTEND.md).

**Asset browser:** search, type, status and sort filters, grid or list, rendering only the visible rows; keyset pagination for 100K+ assets.

![Asset browser](screens/assets.png)

**Lineage graph:** upstream nodes dashed, the current asset bold, downstream solid. Repeated outputs are grouped (for example "Extracted frame ×3"). Clicking an arrow shows the transformation: its type, version, code version, container image and parameters.

![Lineage graph](screens/lineage-graph.png)

The other screens:
- **Upload:** chunked uploads with progress, pause and resume.
- **Processing:** live pipeline runs over server-sent events.
- **Overview, Architecture, Account and security.**
