# Codebase Audit

**Scope:** the entire repository on branch `feature/production-hardening`, at commit `76bc7bd`.
**Method:** every backend module, migration, test, Dockerfile, Compose and Kubernetes manifest, gateway/nginx configuration, Prometheus/Alertmanager/Grafana file and frontend page/component was read, and calls were followed across modules. The existing test suite was executed in the project's own backend image.

**Baseline test result (executed):** `docker run … pytest -q` → **18 passed, 1 skipped** (SQLite; the skipped test needs a running stack and credentials). There are no PostgreSQL, Redis, S3 or worker integration tests, so the PostgreSQL-specific code paths (recursive lineage SQL, advisory locks, JSONB, GIN indexes) currently have **no automated coverage**.

---

## 1. Technology stack (as found)

| Layer | Technology |
|---|---|
| API | FastAPI 0.116 on a single uvicorn process per container, 3 replicas behind nginx (`least_conn`) |
| Persistence | PostgreSQL 16 (SQLAlchemy 2.0, psycopg 3, Alembic) |
| Cache / rate limit / broker | Redis 7.4 (one instance for all three roles) |
| Object storage | MinIO (S3 API) via boto3 |
| Search | OpenSearch 2.19 projection, with PostgreSQL fallback |
| Background processing | Celery 5.5 (Redis broker), two queues: `media`, `media-large`; FFmpeg/FFprobe/Pillow |
| Integration | Transactional outbox table plus a polling dispatcher process |
| Real time | SSE endpoint that polls the `job_events` table |
| Frontend | React 18 + Vite + TypeScript, no UI or state libraries |
| Observability | `prometheus_client`, Prometheus, Alertmanager, Grafana (one dashboard) |
| Deployment | Docker Compose (local) plus Kubernetes manifests with an API HPA |

## 2. What is worth keeping

The codebase is well above a typical prototype. These decisions are sound and will be **retained**:

1. **The normalized lineage model** (`transformations`, `transformation_inputs`, `transformation_outputs`) supports many-to-many transformations, such as a contact sheet built from N frames. It is the right source-of-truth shape.
2. **The transactional outbox** (`outbox_events`) for search projection and job dispatch: DB state and intent are committed atomically.
3. **Direct-to-S3 multipart uploads** with persisted part ETags (`upload_parts`) and reconciliation against `ListParts`, so the browser can resume after a refresh (IndexedDB holds the `File` handle).
4. **Delivery policy**: CDN for small immutable derivatives, a presigned redirect for large objects, and an API proxy only for small or restricted objects. A 10 GB video is never proxied.
5. **Per-execution PostgreSQL advisory locks** for exactly-one-runner semantics, and **deterministic derived-object keys**, so retries reuse rows instead of duplicating them.
6. **Tenant scoping** on every lookup (`tenant_id` predicates, object-key prefix enforcement, neutral 404s).
7. **RFC 7807 problem responses**, a cursor-paginated search with a PostgreSQL fallback, and the readiness/liveness split.
8. **Windowed rendering** in the asset browser, lazy (IntersectionObserver) previews, and SSE reconnect from the last durable event ID.

The plan is therefore **targeted hardening and restructuring, not a rewrite**.

---

## 3. Findings

Priority meaning: **Critical**, correctness or data loss at production scale, or a security exposure; **High**, a blocker for the stated scale or SLA; **Medium**, a significant quality or operability issue; **Low**, hygiene.

### 3.1 Lineage and data model

#### L1. Recursive lineage traversal enumerates paths, not nodes — **Critical**
- **Where:** `backend/app/lineage.py` (`ancestors`, `descendants`)
- **Problem:** the recursive CTE carries a `path` array and uses `UNION ALL`, deduplicating only in the final `GROUP BY`. In a DAG with fan-in/fan-out (frames → contact sheet → …), the number of *paths* grows combinatorially even when the number of *nodes* is small. `LIMIT :node_limit` applies **after** the recursion has fully materialized.
- **Why it matters:** one wide lineage (100K extracted frames of one video, re-combined) can make a single request scan millions of rows while holding a pooled connection. No `statement_timeout` is set.
- **Production impact:** an asset with dense lineage can exhaust the pool on every replica (a self-inflicted DoS) and breach the latency SLO for every tenant.
- **Fix:** add a **closure table** (`lineage_closure(ancestor_id, descendant_id, min_depth, tenant_id)`), maintained in the same transaction as each transformation. Ancestors and descendants become single indexed range scans with true pagination by `(min_depth, id)`. Keep the edge tables as the source of truth, with a rebuild job and a consistency checker. Set a per-statement timeout for lineage queries.

#### L2. Cycle detection is bounded, so it can miss cycles, and it is racy — **Critical**
- **Where:** `lineage.py` `would_create_cycle`; `main.py` `create_transformation`
- **Problem:** it calls `descendants(…, max_depth=64)`, which is truncated at 600 nodes. A cycle longer than 64 hops, or behind more than 600 nodes, is **not detected**. The check runs without a lock, so two concurrent transformations (A→B and B→A) can both pass.
- **Impact:** a cycle corrupts lineage. Every later traversal relies on path-based cycle guards, and reproducibility claims become false.
- **Fix:** with a closure table, the check is the exact O(1) lookup `EXISTS(closure WHERE ancestor=output AND descendant=input)`. Serialize lineage writes per tenant with `pg_advisory_xact_lock(tenant_hash)`; contention is low because writes are small.

#### L3. A derived asset can be "produced" by several transformations — **High**
- **Where:** `models.py` `TransformationOutput` (PK `(transformation_id, asset_id)`, no unique constraint on `asset_id`)
- **Problem:** nothing prevents an asset from being the output of two transformations, so "how was this asset produced?" has no single answer.
- **Fix:** add `UNIQUE(asset_id)` on `transformation_outputs`: an immutable derived asset has exactly one producing transformation. Backfill check: the migration fails loudly if duplicates exist.

#### L4. Registering a derived asset and its lineage takes two non-atomic API calls — **High**
- **Where:** `POST /api/v1/assets` then `POST /api/v1/transformations`
- **Problem:** an external producer must register the output asset first, then the transformation. A crash between the calls leaves an orphan derived asset with **no lineage**, which breaks the requirement that a derived asset never exists without its transformation.
- **Fix:** add `POST /api/v1/assets/{asset_id}/transformations`, which registers the transformation **and** creates its derived output asset(s) in one transaction (with idempotency). Keep `/transformations` for linking existing assets, such as many-input jobs.

#### L5. The initial migration is generated from live models — **High**
- **Where:** `alembic/versions/0001_initial_schema.py` (`Base.metadata.create_all`)
- **Problem:** revision `0001` creates **whatever the models look like today**. On a fresh database, later migrations become no-ops (hence the `if column not in …` guards in 0002/0003), and schema history is not reproducible. Adding a model column without a migration "works" on fresh installs and fails on upgrades.
- **Impact:** migrations stop being a reliable contract; zero-downtime expand/contract upgrades are impossible to reason about.
- **Fix:** freeze 0001 as explicit DDL for the schema it historically produced, make 0002/0003 plain migrations, and add a CI check that runs `alembic upgrade head` on empty PostgreSQL and compares against the models (`alembic check`).

#### L6. JSON columns that should be JSONB, and missing indexes — **Medium**
- **Where:** `Transformation.parameters`, `PipelineExecution.parameters/result_summary`, `JobEvent.payload` use `JSON` (not `JSONB`) on PostgreSQL. `idempotency_records` has no expiry index; `outbox_events` uses a full (not partial) index.
- **Fix:** convert to JSONB where queried; add a partial index `outbox_events (created_at) WHERE published_at IS NULL`; add an index for idempotency TTL cleanup.

### 3.2 API layer

#### A1. `main.py` is a 1,986-line god module — **High** (maintainability)
- **Problem:** routing, validation, business rules, transactions, cache invalidation, storage calls and outbox writes for nine domains live in one file. There is no service layer to unit-test without HTTP.
- **Fix:** a modular monolith: `app/api/routes/{auth,assets,uploads,lineage,pipelines,admin,ops}.py` (thin), `app/services/*` (transactions and rules), `app/infra/*` (S3, Redis, OpenSearch, Celery adapters). Move code incrementally with the tests kept green; no behavior change in the move step.

#### A2. Every authenticated request costs two database round trips, even on a cache hit — **High**
- **Where:** `security.current_user` (`db.get(User)`), `authorized_user` → `ensure_quota` (`db.get(TenantQuota)`)
- **Problem:** `GET /assets/{id}` with a Redis hit still performs two primary-database queries. At 10K RPS that is ≥ 20K QPS on PostgreSQL before any business query, which makes the Redis cache largely ineffective.
- **Fix:** cache the principal and quota in Redis (short TTL, 30–60 s, explicit invalidation on deactivation or quota change) with an in-process LRU in front (5–10 s). The JWT already carries `tenant_id` and `role`.

#### A3. Thread pool larger than the DB pool causes pool-timeout cascades under load — **High**
- **Where:** sync `def` endpoints run on Starlette's default 40-thread pool, but `db_pool_size=8, max_overflow=4` (12 connections).
- **Problem:** past 12 concurrent DB-bound requests, threads block for up to 10 s (`pool_timeout`) and then fail with a 500. There is no backpressure or load shedding.
- **Fix:** align thread-pool and connection-pool sizes, add a per-replica concurrency limiter that returns `503 + Retry-After` quickly instead of queueing, add PgBouncer (transaction pooling) in front of PostgreSQL, and set `statement_timeout` / `idle_in_transaction_session_timeout`.

#### A4. Idempotency is not race-safe and not request-bound — **High**
- **Where:** `create_asset` (check, then insert)
- **Problem:** two concurrent requests with the same key both miss the lookup; the second fails on the unique constraint and returns **409 "already registered"** instead of replaying the first response. A reused key with a *different* body silently returns the first response.
- **Fix:** a generic idempotency helper: insert an `in_progress` record first (unique constraint), store a request fingerprint (SHA-256 of the canonical body), replay on match, return 422 on fingerprint mismatch and 409 while in progress. Apply it to asset registration, transformation registration, upload creation and pipeline start. Add a TTL cleanup.

#### A5. Success is reported before fallible side effects finish, and errors are swallowed — **Medium**
- **Where:** `delete_asset` calls `search_service.delete_asset` **after** commit with no try, so an OpenSearch outage returns a 500 for a delete that succeeded. `create_asset` and `update_asset` index synchronously with `refresh="wait_for"` in the request path and swallow failures with a bare `except: pass`.
- **Fix:** the projection is already covered by the outbox, so remove synchronous indexing from request handlers entirely (lower latency, no `wait_for` refresh) and let the dispatcher project. Never mask a post-commit error as a request failure.

#### A6. No `GET /api/v1/assets` list endpoint; inconsistent list contracts — **Medium**
- **Problem:** listing exists only as `POST /assets/search`; `list_pipelines` uses `limit` with no cursor; `pipeline-events` uses `after_id`. Response envelopes differ.
- **Fix:** add `GET /api/v1/assets` (filters via query params, cursor pagination, `{items, next_cursor}`) and standardize one pagination envelope for every list endpoint.

#### A7. Unbounded queries in dashboard endpoints — **High**
- **Where:** `pipeline_summary` loads **every completed execution** of the tenant into memory to compute averages; `asset_statistics` runs three full aggregates per call (the browser calls it on every page append); `readiness` runs `COUNT(*)` on the outbox and pipelines tables **on every probe**.
- **Fix:** aggregate in SQL over bounded windows (`avg(completed_at - started_at)` over the last hour), cache statistics for 30–60 s, and move the outbox and queue gauges to a periodic background collector; probes must be O(1).

#### A8. Rate limiting is effectively disabled and fails open — **High**
- **Where:** defaults `request_rate_limit_per_minute=1_200_000`; nginx `limit_req rate=20000r/s burst=20000`
- **Problem:** the limits are too high to protect anything. On a Redis outage the fallback is per-process, so the effective limit becomes `limit × replicas × processes`. The fixed one-minute window allows a 2× burst at window edges. There is **no concurrent-request limit**, the control that actually stops a noisy tenant with slow requests.
- **Fix:** a Redis token bucket (atomic Lua) per tenant and per principal with realistic defaults, a per-tenant concurrent in-flight limit (a Redis counter with lease TTL), and fail-**closed** for expensive write endpoints and fail-open with a conservative local budget for reads, documented explicitly.

#### A9. Quota checks are check-then-act and use full-table aggregates — **Medium**
- **Where:** `quotas.assert_upload_allowed` (`SUM(size_bytes)` over all tenant assets per upload); `assert_pipeline_allowed`
- **Problem:** O(assets) per upload, and concurrent uploads can each pass the check and jointly exceed the quota.
- **Fix:** a `tenant_usage` counter row updated transactionally (`UPDATE … SET reserved = reserved + :n WHERE reserved + :n <= limit RETURNING`), which is atomic, O(1) and race-free. Reconcile nightly against the true sum.

### 3.3 Storage and delivery

#### S1. Upload completion does not verify what was declared — **High**
- **Where:** `complete_upload` / `_persist_completed_upload`
- **Problem:** the declared `size_bytes` and the quota reservation are based on client input; at completion, the provider size simply **overwrites** it. A client can declare 1 MB and upload 10 GB, bypassing the quota and the per-upload limit. There is no checksum verification.
- **Fix:** after `CompleteMultipartUpload`, `HEAD` the object and reject (and delete) it if `size != declared` or `size > limit`. Support an optional client SHA-256, verified asynchronously by the worker, with `verifying → available | failed`.

#### S2. Orphaned multipart uploads are never cleaned up — **High**
- **Where:** `abort_upload` swallows S3 errors; abandoned sessions have no expiry
- **Problem:** incomplete multipart parts accrue storage cost indefinitely, and `active` sessions count against the tenant's active-upload quota forever.
- **Fix:** add a session `expires_at` and a periodic reaper that aborts expired provider uploads and marks sessions `expired`. Recommend an S3 lifecycle rule `AbortIncompleteMultipartUpload` (7 days) as the backstop, configured in `minio-init.sh`.

#### S3. No circuit breaker or bulkhead around S3 — **Medium**
- **Problem:** boto3 adaptive retries (4 attempts, 60 s read timeout) run inside request threads. During an S3 brownout, every API thread waits up to minutes, consuming the whole thread pool, so metadata endpoints that do not need S3 fail too.
- **Fix:** separate short timeouts for the API (connect 2 s, read 5 s, ≤ 2 attempts with jitter) from the long ones used by workers; add a circuit breaker so the API returns `503 storage_unavailable` immediately while open. Presigned-URL generation is local (no network) and keeps working.

#### S4. Range proxy returns 206 even when S3 ignored the range — **Low**
- **Where:** `proxy_asset_content`
- **Fix:** derive the status from the presence of `ContentRange` in the S3 response, and validate the `Range` syntax (single range, `bytes=` unit) before forwarding.

### 3.4 Background processing

#### W1. Long tasks exceed the Redis broker visibility timeout, and stuck executions are never reaped — **Critical**
- **Where:** `worker.py` (Redis broker, `acks_late`); default visibility timeout 1 h; frame extraction is allowed 6 h, full clip 2 h
- **Problem:** any task running past the visibility timeout is **redelivered** to another worker. The advisory lock makes the duplicate return immediately, and the duplicate **acks the message**. If the original worker then dies, nothing redelivers it and the execution stays `running` **forever**. There is no reaper for stale `running` executions and no heartbeat.
- **Fix:** set `broker_transport_options.visibility_timeout` above the maximum task time limit; set `task_time_limit`/`soft_time_limit` per queue; record a worker **heartbeat** (`heartbeat_at`) on the execution; and run a periodic reaper that re-queues executions whose heartbeat is stale and whose advisory lock is free.

#### W2. Redis is both the broker and an LRU cache — **Critical**
- **Where:** `docker-compose.yml` runs Redis with `--maxmemory-policy allkeys-lru`
- **Problem:** under memory pressure, Redis may **evict Celery queue keys and rate-limit counters**, silently losing jobs (recovered only if the outbox still has them, which it does not after publishing).
- **Fix:** split roles: a **broker** Redis with `noeviction` and AOF, and a **cache** Redis with `allkeys-lru`. In Kubernetes, use separate instances (or a managed queue).

#### W3. No dead-letter handling; permanent errors are retried — **High**
- **Where:** `process_media_pipeline` retries **every** exception, including permanent ones (size mismatch, corrupt media, unsupported codec)
- **Fix:** classify errors as transient (network, S3 5xx, DB OperationalError) or permanent (validation, decode). Retry only transient errors, with exponential backoff and jitter. After the last attempt, or on a permanent error, move to a **dead-letter** state (`dead_lettered`), with a DLQ table and API, metric and alert, plus manual requeue.

#### W4. Worker metrics are never scraped — **High** (observability)
- **Where:** `prometheus.yml` scrapes only the API replicas; Celery workers expose no metrics endpoint
- **Problem:** `PIPELINE_EXECUTIONS`, `PIPELINE_STAGE_LATENCY`, `FRAME_*` and `PIPELINE_ACTIVE` are incremented **inside worker processes** and never reach Prometheus. The `MediaPipelineFailures` and `MediaPipelineStageP95Slow` alerts **can never fire**.
- **Fix:** start a metrics HTTP server in each worker (`prometheus_client` multiprocess mode, matching Celery's prefork) and add scrape jobs, plus Postgres, Redis and Celery-queue exporters for saturation metrics.

#### W5. The dispatcher is a single poller without row claiming — **Medium**
- **Where:** `dispatcher.py` (Kubernetes runs `replicas: 2`)
- **Problem:** two replicas select the same unpublished events (no `FOR UPDATE SKIP LOCKED`), causing duplicate publishes. They are mostly harmless thanks to idempotent consumers, but double the broker load. Unknown event types stay unpublished **forever**, growing the outbox and its gauges.
- **Fix:** claim batches with `SELECT … FOR UPDATE SKIP LOCKED`, record `attempts`/`last_error`, back off per event, and route unknown or poisoned events to a dead-letter status instead of retrying forever. Use structured logs instead of `print`.

#### W6. `media_pipeline.py` is a 1,936-line module — **Medium**
- **Fix:** split it into `processing/{probe,frames,clips,images,visualization,registry}.py`, with one place (`registry.register_derived_asset`) owning "upload object → checksum → asset + transformation + closure + outbox" in one transaction.

#### W7. Worker isolation and the forced-termination requirement are absent — **High**
- **Problem:** all tenants share the same worker processes; there is no per-tenant concurrency or fair scheduling, and no way to stop a runaway tenant's in-flight FFmpeg work other than cooperative cancellation (checked only *between* stages, so a 6-hour FFmpeg call cannot be interrupted).
- **Fix:** see §3.5.

### 3.5 Multi-tenancy and noisy-neighbour control

#### T1. No per-tenant fair scheduling or in-flight limits; no enforcement escalation — **High**
- **Problem:** one tenant can fill both queues (`max_active_pipelines` is checked racily and only at enqueue time), so other tenants' jobs wait behind it.
- **Fix (layered, cheapest first):**
  1. **Admission:** token-bucket rate limits plus concurrent in-flight limits per tenant (A8); atomic quota reservations (A9).
  2. **Fair scheduling:** per-tenant worker slots (a Redis semaphore with leases); a job that cannot get a slot is deferred, not run.
  3. **Throttle state:** a `tenant_enforcement` record (`normal → throttled → suspended`) checked at admission. Throttled tenants get `429` for new work and their queued jobs are held.
  4. **Graceful stop:** cooperative cancellation flags, checked inside long loops, not only between stages.
  5. **Scoped forced termination:** each media subprocess runs in **its own process group** (`start_new_session=True`), registered in a `workload_processes` table with `(tenant_id, execution_id, host, pgid)`. Enforcement signals only the registered process groups of the offending tenant on that host (`SIGTERM`, grace period, then `SIGKILL` via `os.killpg`). This is the scoped "pkill" equivalent: **never** a name-pattern `pkill`, never built from API input, and it cannot touch other tenants or the worker's own process. In Kubernetes the same boundary is a per-execution Job/pod, and termination deletes that pod.
  6. **Audit and recovery:** every action is written to `audit_events`; automatic recovery to `normal` after a cool-down if metrics are back under threshold.
- **Assessment:** forced termination is the **last resort**. Admission control and fair scheduling prevent the vast majority of noisy-neighbour impact; killing in-flight work wastes compute and must be rare, scoped and audited.

### 3.6 Security

#### X1. Insecure defaults reach running deployments — **Critical**
- **Where:** `config.py` defaults `jwt_secret="change-me-in-production"`, `s3_access_key/secret="minioadmin"`; `.env.example` contains a usable JWT secret; Grafana `admin/admin`; PostgreSQL, OpenSearch (security plugin disabled) and MinIO ports published to the host.
- **Impact:** if an environment variable is missing in production, the service **starts** with a public, well-known signing secret, so anyone can mint tokens for any tenant.
- **Fix:** refuse to start when `ENVIRONMENT != local` and secrets are defaults or too short; bind infrastructure ports to `127.0.0.1` in Compose; source secrets from Kubernetes Secrets (document an external secret manager).

#### X2. Unmaintained authentication libraries; tokens lack audience and issuer — **High**
- **Where:** `python-jose` (unmaintained, past CVEs), `passlib` (unmaintained; warns on Python 3.12, breaks on 3.13 `crypt` removal)
- **Fix:** move to `PyJWT` with `iss`/`aud` validation and an explicit algorithm allow-list, and to the `bcrypt` library directly. Add login throttling per account and per IP (credential stuffing).

#### X3. Dead, tenant-unsafe code shipped in the image — **High**
- **Where:** `backend/app/services.py` (not imported anywhere) contains a second `StorageService` with hardcoded settings and a `lineage()` function whose recursive query and asset lookup have **no tenant predicate**.
- **Impact:** not reachable today, but it is a cross-tenant data-leak hazard waiting for an import.
- **Fix:** delete it.

#### X4. Metadata filter injection and an unindexed fallback — **Medium**
- **Where:** `search.py` uses user-supplied metadata **keys** in OpenSearch field paths (`metadata.{key}.keyword`); the PostgreSQL fallback uses `CAST(metadata AS TEXT) ILIKE '%"key":%value%'` (matches wrong keys or values, treats `%`/`_` as wildcards, cannot use the GIN index).
- **Fix:** validate keys (`^[A-Za-z0-9_.-]{1,64}$`), use JSONB containment (`metadata @> :doc`, served by the existing GIN index) in the fallback, and escape `ILIKE` patterns.

#### X5. Delivery and cache-header issues — **Low/Medium**
- `Content-Disposition` is built from the filename with only quotes stripped; use RFC 6266 `filename*` encoding.
- `refresh_part_urls` returns presigned URLs without binding `Content-Length`/`Content-MD5`.

### 3.7 Observability

#### O1. No structured logs and no tracing — **High**
- **Problem:** the services log with `print`. There are no request, trace, tenant, asset or job identifiers in logs, and no OpenTelemetry. A failing upload cannot be followed from API to S3 to queue to worker.
- **Fix:** JSON logging (stdlib `logging` with a JSON formatter and `contextvars` for request, trace, tenant and job IDs), with redaction of `Authorization`, presigned-URL signatures and passwords; OpenTelemetry instrumentation for FastAPI, SQLAlchemy, Redis, botocore and Celery (propagating trace context through task headers), with an OTLP collector plus a Jaeger/Tempo option in Compose.

#### O2. Metric cardinality and coverage gaps — **Medium**
- Unmatched routes fall back to the **raw URL path** as a label (`instrument_request`), so a 404 scan creates unbounded series. Use a fixed `"unmatched"` label.
- Missing: per-tenant request, throttle and in-flight metrics (bounded); DB query latency; Redis hit ratio and latency; queue depth per queue; DLQ size; upload failures; S3 throttling (`SlowDown`) classification.

#### O3. Readiness semantics — **Medium**
- Readiness returns `ready` when Redis is down, but the Celery broker *is* Redis, so pipeline starts silently pile up in the outbox. That is acceptable only if documented as degraded mode, and the dashboard must show it. The probe also does table scans (A7).

### 3.8 Frontend

#### F1. One preview API call per visible card — **Medium**
- **Where:** `components/Common.tsx` `AssetPreview` calls `/assets/{id}/preview` for every visible card (60 per page), each of which runs a descendant traversal server-side.
- **Fix:** return a `preview_url` (or `thumbnail_asset_id`) inline in search results; the derived thumbnail is known at processing time and can be stored on the source asset row.

#### F2. Lineage graph loads the whole bounded subgraph at once — **Medium**
- **Where:** `LineagePage.tsx` loads up to 600 + 600 nodes in one request and renders all of them as SVG.
- **Fix:** paginated, on-demand expansion: load depth-1 neighbours, expand a node on click (parents/children endpoints with cursors), and cluster siblings above a threshold ("+ 2,431 frames") with a summary node.

#### F3. Assorted — **Low**
- Statistics are refetched on every page append (`items.length` dependency).
- `frontend/package.json` has no lockfile, and build tools are listed as runtime dependencies, so builds are non-reproducible.
- There are no frontend tests (`vitest` is installed, but no tests exist).

### 3.9 Deployment, CI and repository hygiene

#### D1. No CI pipeline — **High**
- **Fix:** GitHub Actions running backend lint (ruff), type checks (mypy on services/domain), unit tests (SQLite), integration tests (PostgreSQL/Redis/MinIO service containers), frontend `tsc` + build + vitest, `docker build`, and dependency audit (`pip-audit`, `npm audit --omit=dev`).

#### D2. Compose and image issues — **Medium**
- `pytest` ships in the production requirements; the image runs as root until the final `USER`; no `HEALTHCHECK` in the image itself.
- The `zap-*` services mount `./security`, which does not exist in the repo (`zap-authenticated.sh` missing), so the security profile fails.
- `bootstrap.py` loads **every asset** into memory to reindex: unbounded at millions of rows. Use keyset batches.
- The README's "startup problem" block runs `docker system prune -a --volumes` and removes **all images, containers and volumes on the machine**, not just this project's. Replace it with project-scoped commands (`docker compose down -v`).

#### D3. Single uvicorn process per container — **Low**
- This is acceptable in Kubernetes (scale pods, not processes), but means Compose capacity is three event loops. Document it, and size the thread pool and DB pool per process (A3).

---

## 4. Highest-risk items (fix first)

| # | Finding | Why first |
|---|---|---|
| 1 | W2 Redis broker eviction | silent job loss |
| 2 | W1 visibility timeout and no reaper | executions stuck forever |
| 3 | L1/L2 lineage traversal and cycle detection | correctness plus self-DoS; core assignment feature |
| 4 | X1 insecure default secrets | full tenant compromise if misconfigured |
| 5 | S1 upload size verification | quota bypass |
| 6 | A2/A3 per-request DB round trips and pool mismatch | blocks every scalability target |
| 7 | L5 frozen migrations | needed before any schema change is safe |
| 8 | W4/O1 worker metrics, logs, tracing | cannot operate or prove the SLO without them |

## 5. Claims that must not be made yet

- **10K RPS / 99.9 % availability:** nothing in the repository measures either. The k6 script exists, but no results are recorded. These remain **design targets** until load-tested; see `docs/SCALABILITY.md` (to be written) for the method and the numbers actually measured on this hardware.
- **"Exactly once" processing:** the advisory lock gives *at most one concurrent runner*. Effects are *at least once*, made safe by idempotent writes. Documentation should say so.
