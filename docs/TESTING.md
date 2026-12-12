# Testing

| Layer | Count | Runs against | Command |
|---|---|---|---|
| Backend unit | 25 | no services | `make test-unit` |
| Backend integration | 69 | **real** PostgreSQL 16, Redis, MinIO, FFmpeg (Compose test stack) | `make test` |
| Migrations | — | PostgreSQL | upgrade → downgrade `0003` → upgrade → `alembic check` (CI) |
| Static | — | — | `make lint` (ruff, ESLint, tsc), `make typecheck` (mypy) |
| Frontend unit | 22 | Vitest (node) | `cd frontend && npm test` |
| Lineage benchmark | — | PostgreSQL | `python -m tests.perf.bench_lineage` (in the test container) |
| Load smoke | — | running stack | `make load-smoke` (k6) |
| Load / spike / noisy neighbour | — | running stack | `make load-test` (k6) |
| End-to-end | — | running stack | CI job `e2e-smoke`: full Compose stack + k6 smoke |

Current results (2026-12-12): **94 backend tests pass, 0 skipped**, ruff and mypy are clean, **22 frontend tests pass**, ESLint reports 0 warnings, and type-check and the production build pass.

The machine-readable reports are in [`docs/evidence/tests/`](evidence/tests/): `backend-junit.xml` from the Compose test stack (Python 3.12, PostgreSQL 16, Redis 7.4, MinIO) and `frontend-junit.xml` from Vitest. Both suites run **in Docker**, so they need no local Python or Node install:

```bash
docker compose -f docker-compose.test.yml up -d --wait test-postgres test-redis test-minio
docker compose -f docker-compose.test.yml run --rm backend-tests        # full backend suite
docker compose build frontend                                           # tsc, ESLint, Vitest, production build
```

Running the tests on the host instead needs `pip install -r backend/requirements-dev.txt` (it provides `psycopg`) and a fresh `npm ci` in `frontend/`. A copied `node_modules` folder does not work on another OS or CPU: Vite's bundler ships a native binary per platform, which is why release archives (`make package`) never include `node_modules`.

## Why integration tests use real services
Lineage SQL (advisory locks, `ON CONFLICT`, JSONB containment, `SKIP LOCKED`), multipart uploads and FFmpeg process-group termination cannot be faked meaningfully. `tests/conftest.py` skips integration tests unless `DATABASE_URL` is PostgreSQL. It recreates the schema once per session via `alembic upgrade head` (so the tests also exercise migrations) and truncates tables and flushes Redis between tests.

## What the backend tests prove

**Lineage (`test_lineage.py`)**
- Chains and diamonds traverse correctly in both directions (ancestors negative depth, descendants positive); keyset pagination over descendants.
- Cycle rejection (`409 lineage_cycle`), and an output that already has a producing transformation is rejected.
- Lineage never crosses tenants.
- **Concurrent opposite edges:** `A→B` and `B→A` registered in parallel threads; exactly one succeeds.
- **Property test:** random DAGs → `verify_closure` reports closure = transitive closure of the edges; `rebuild_closure` reproduces it.

**Assets and API (`test_assets_api.py`)**
- Registration requires an existing object under the tenant's prefix, is durable and readable back; metadata limits are enforced.
- Idempotency replay, and key reuse with a different body (422); metadata update and soft delete; statistics follow changes.
- Search falls back to PostgreSQL with a stable keyset cursor.
- Delivery decision (proxy vs. presigned) and Range requests (206, and 416 with `Content-Range: bytes */size`).

**Integrity and object identity (`test_integrity.py`)**
- Multipart upload and registration with a correct, wrong, missing and malformed SHA-256. A wrong one is refused (`409`) and the upload's storage reservation released; a missing one is replaced by the server's own digest; a malformed one fails validation (`422`) before anything is stored.
- Client-declared S3 object metadata is never treated as a checksum.
- Objects above `CHECKSUM_INLINE_MAX_BYTES` stay `verifying` (download refused) until an `integrity_check` worker run hashes them. With a wrong checksum they end `failed` and are never served.
- On a versioned bucket, a key overwritten after registration still serves the catalogued version, and presigned URLs carry `versionId`.

**Concurrency and dependency failure (`test_concurrency.py`)**
- Duplicate delivery, renewable worker leases, racing upload completion, admission without Redis.
- Lock connections never sit `idle in transaction` (the database would end them after 30 s and drop the lock).
- **Redis down:** the tenant's worker cap is still enforced, through PostgreSQL slot locks; a job beyond the cap is re-queued, not run.
- In-flight request leases are renewed while a request runs, expire when their process dies, and are never revived after release.

**Uploads and tenancy (`test_uploads_and_tenancy.py`)**
- Multipart upload against MinIO: resume state, completion reconciling parts from storage, declared-size mismatch rejected with the storage reservation released, abort releases the reservation.
- The storage quota is enforced atomically under concurrency.
- Cross-tenant access returns 404.
- Rate limiting returns 429 with `Retry-After`; suspend and restore a tenant; login is rate-limited and does not reveal which emails exist.

**Workers (`test_workers.py`, `test_frame_lineage_persistence.py`)**
- A real FFmpeg pipeline on a generated video produces derivatives with lineage.
- **Scoped termination:** cancelling an execution kills only its own FFmpeg process group (a bystander job on the same worker completes); suspending a tenant aborts its running work in **under 5 s**.
- Outbox: exponential backoff and dead-lettering after the attempt limit; each event is published once under concurrent dispatchers.
- The reaper requeues executions with stale heartbeats.
- Frame batches persist assets, one retry-safe transformation and closure rows together; all frame modes, processed-clip modes and derived images produce real files; dense frame policies are rejected before unbounded extraction and routed to the large queue.

**Unit (`tests/unit`)**
- Route contracts: required endpoints exist; 204 responses declare no body (checked through OpenAPI); 401 is `problem+json`; `/metrics` is scrapeable with gzip (guards against the double-compression bug found in this work).
- Upload part sizing (S3 10,000-part limit), frame-extraction cardinality and policy, schema metadata (unique index names, foreign keys, closure indexes for both directions), lenient OpenSearch query construction (fuzzy plus prefix match).
- Logging: request id and tenant are captured on the request thread even though lines are written by a background thread; tracebacks survive the queue and are redacted; a full queue drops instead of blocking; access-log sampling always keeps failures and slow requests.

## Frontend tests
- `shared/api/client.test.ts`: RFC 9457 problem fields on `ApiError`; `Retry-After` honoured (capped at 30 s), otherwise jittered exponential backoff.
- `shared/lib/sse.test.ts`: events split across chunks, keep-alives ignored, multi-line data, CRLF.
- `features/uploads/multipartUpload.test.ts`: missing parts and byte ranges; concurrency scaled by size; resume uploads only missing parts; transient part failure retried; final failure leaves no sibling running; pause.
- `features/lineage/model.test.ts`: columns by the server's signed depth, sibling grouping, fallback edge walk, neighbours per direction.
- `shared/lib/routing.test.ts`: deep-link round-trip and fallback for unknown pages.

## Load tests (`tests/load`)
- `lib.js`: shared helpers (login, tenant setup, seeding through the real upload flow, lineage chains). `STORAGE_REWRITE` lets k6 in a container reach presigned `localhost:9000` URLs while keeping the signed `Host` header.
- `smoke.js`: about 40 s, 5 VUs; every hot endpoint must answer 100% correctly. Runs in CI.
- `load.js`: ramp → spike → hold → cool-down for a well-behaved tenant, plus a noisy tenant far above its quota. Thresholds assert the well-behaved tenant's error rate stays < 0.1% and latency SLOs hold. The noisy tenant reads the other tenant's assets, so every answer must be 404 or 429: never 200 (isolation) and never 5xx. k6 runs inside the Compose network (`LOAD_NETWORK`), because Docker Desktop's port forwarding adds latency spikes of its own. Results so far: [SCALABILITY.md](SCALABILITY.md#what-was-measured).

## Running everything locally
```bash
make test            # backend unit + integration (starts and reuses the test stack)
make lint typecheck  # static checks
make frontend-check  # frontend tests + production build
make up && make load-smoke SMAS_ADMIN_EMAIL=you@example.com SMAS_ADMIN_PASSWORD=...
make load-test BASELINE_RPS=300 SPIKE_RPS=900 WARMUP=30s RAMP=60s HOLD=2m   # laptop-sized profile
make test-down       # remove the test stack
```

## Not covered yet
- Browser end-to-end tests (Playwright) for the console flows; these were checked manually in this work.
- Chaos tests that kill PostgreSQL or Redis during a load run. The degradation paths are tested at integration level, with an unreachable Redis.
- A 10 GB upload through the full stack (the size-independent logic is tested with small parts).
