# Design Decisions

Short architecture decision records. Each says what was decided, why, and what we gave up.

## 1. Modular monolith, scaled by process type
**Decision:** one codebase with module boundaries (`api`, `services`, `infra`, `processing`, `workers`), deployed as separately scaled processes (API, dispatcher, maintenance, two worker pools).
**Why:** an asset, its lineage and its job state must commit together. Microservices would turn every registration into a saga with no scaling benefit, because process types already scale independently.
**Trade-off:** one deploy unit and one shared database schema. Mitigated by expand/contract migrations and the module dependency rule (routers never touch SQL; services never touch HTTP).

## 2. PostgreSQL closure table for lineage
**Decision:** edges in `transformation_inputs/outputs` are the source of truth; `lineage_closure(ancestor, descendant, min_depth)` is maintained in the same transaction.
**Why:** measured 30–50× faster traversal than a recursive CTE, and constant page cost (0.1–2 ms even for 40K descendants). Both directions are index range scans with natural `(depth, id)` keyset ordering.
**Alternatives rejected:** a graph database (a second source of truth, with no transaction shared with asset registration); recursive CTE only (cost grows with graph size, so deep or wide lineage is unbounded on the hot path); materialized path (breaks with multiple parents).
**Trade-off:** O(n²) rows for long chains, and heavier writes. Acceptable for wide, shallow media lineage; `rebuild-closure` / `verify-closure` keep it auditable.

## 3. Per-tenant advisory lock for lineage writes
**Why:** the cycle check and the closure insert must see a consistent graph; a global lock would serialize every tenant. `pg_advisory_xact_lock(hash(tenant))` makes concurrent `A→B` / `B→A` safe (tested) while tenants proceed in parallel.

## 4. Transactional outbox for every side effect
**Decision:** search indexing and job dispatch are written as `outbox_events` in the caller's transaction; a dispatcher publishes them with `FOR UPDATE SKIP LOCKED`, retries with backoff and dead-letters after 10 attempts.
**Why:** "durable before success" without dual writes. A crash between commit and publish loses nothing; OpenSearch can be rebuilt entirely from PostgreSQL.
**Trade-off:** eventual consistency for search (normally under a second). The response always reflects PostgreSQL.

## 5. Bytes never pass through the API
**Decision:** presigned multipart uploads, and presigned or CDN downloads; the API proxies only objects under 5 MiB. Each asset has a `visibility` column (`private` default, `restricted`, `public`): only `public` assets (set by an administrator) may use the CDN; `restricted` assets get 60-second links whose issue is audited. Security policy is a typed, audited column, never a user-editable metadata key.
**Why:** 10 GB objects and 50–200 ms S3 latency would otherwise tie up API workers; this keeps the API a metadata service whose capacity is measured in requests, not bandwidth.
**Trade-off:** clients must handle multipart uploads (the console's upload engine and the API examples do).

## 6. Two Redis instances
**Decision:** `redis-cache` (allkeys-LRU, evictable) and `redis-broker` (noeviction, AOF).
**Why:** cache pressure must never evict queued jobs or rate-limit state that must not be lost, and a broker outage must not be confused with a cache miss.

## 7. Noisy-neighbour control in layers, ending in forced termination
**Decision:** token bucket and in-flight caps per tenant → escalation `normal → throttled → suspended` → termination of only that tenant's running FFmpeg process groups.
**Why:** rate limits alone do not stop work that was already accepted (a 10 GB transcode). Process groups give a precise kill switch: SIGTERM, a grace period, then SIGKILL, with the zombie leader reaped so termination is observed in under 5 s.
**Trade-off:** terminated work must be retried by the tenant after restore; this is recorded in job events and the audit log.

## 8. Shed load early instead of queueing
**Decision:** each replica caps in-flight requests (`503 overloaded` + `Retry-After`); database statement timeouts of 5 s (3 s for lineage); pool timeout 3 s; the gateway does **not** retry 503s on siblings.
**Why:** under a spike, fast rejections keep latency bounded and protect PostgreSQL. In load tests the system degraded to 503s with p99 under 1.2 s instead of timing out. Retrying deliberate sheds would amplify the overload.

## 9. Keyset pagination and opt-in totals
**Why:** `OFFSET` and `COUNT(*)` grow with table size; the console browses 100K+ assets. Totals are computed only when asked for, on the first page.

## 10. OpenSearch as an optional projection
**Decision:** search reads OpenSearch when it is healthy and falls back to PostgreSQL (JSONB containment + keyset) otherwise; `search_backend` in the response says which.
**Why:** search availability should not depend on a secondary store. A load test exposed that this fallback can **hide** a broken projection (a stale index name), so the backend in use is now reported and monitored.

## 11. RFC 9457 problem details with stable codes
**Why:** clients (and the console) branch on `code` and `retryable`, not on English text; `request_id` ties a failure to logs and traces.

## 12. Frontend: feature-sliced modules, no state library
**Decision:** `app → features → entities → shared`, each feature owning its page, API calls and logic. React state plus small hooks; no Redux or React Query.
**Why:** the console has five largely independent screens; feature folders keep each one self-contained, and pure modules (`model.ts`, `multipartUpload.ts`, `sse.ts`) are unit-tested without a DOM.
**Trade-off:** cross-page caching is manual; acceptable at this size.

## 13. Evidence before claims
Targets (10K req/s, 99.9%) are labelled as targets until measured. Measurements are recorded with their hardware in `docs/evidence/`. The load tests in this work found two real defects (gateway DNS pinning, a stale search projection) that functional tests could not.
