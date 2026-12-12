# Implementation Plan

Derived from `docs/CODEBASE_AUDIT.md` (finding IDs in brackets). Principles: keep the app runnable after every phase, make small verifiable steps, add no new infrastructure unless a finding requires it, and **label targets as targets until they are measured**.

Each phase ends with a **verification gate**. The next phase starts only after the gate passes, and results are recorded in `docs/PROGRESS.md`.

## Target architecture (summary)

A **modular monolith**: one backend codebase deployed as independently scalable process types (API, dispatcher, workers per queue, reaper). The full write-up, with a Mermaid diagram, goes in `docs/ARCHITECTURE.md`.

```
backend/app/
  api/            thin FastAPI routers + dependencies (auth, pagination, idempotency)
  domain/         pure rules: lineage invariants, delivery policy, error taxonomy
  services/       transactions + orchestration (assets, uploads, lineage, pipelines, tenancy)
  infra/          adapters: s3, redis (cache/ratelimit/semaphores), opensearch, celery, telemetry
  processing/     media pipeline split by stage + derived-asset registry
  workers/        celery app, tasks, dispatcher, reaper, enforcement agent
```

Microservices are **rejected**: the domains share one transactional database (lineage must be atomic with assets), and team size and operational cost do not justify it. Independent scaling is achieved by process type, not by service boundary.

---

## Phase 0: Safety net (before any refactor)
1. Add a PostgreSQL-backed integration test harness (Compose test profile: postgres, redis, minio) so lineage SQL, advisory locks and JSONB paths are actually exercised.
2. Characterization tests for current behavior: asset register/get, upload create/complete, transformation register, ancestors/descendants, delivery-mode selection, tenant isolation (a cross-tenant 404).
3. Delete dead code `services.py` [X3].
4. Commit the frontend lockfile [F3].

**Gate:** unit (SQLite) and integration (PostgreSQL) suites green; frontend build green.

## Phase 1: Foundations
1. Freeze migration `0001` as explicit DDL; normalize 0002/0003; add an `alembic check` CI step [L5].
2. Settings hardening: fail fast on default secrets outside `local`; bind infrastructure ports to localhost [X1].
3. Structured JSON logging with context variables and redaction; replace `print` [O1].
4. Error taxonomy (`TransientError`, `PermanentError`, `ConflictError`, …) mapped to problem types with stable `code` fields [A5].
5. Split Redis roles: broker (`noeviction`, AOF) versus cache (`allkeys-lru`) [W2].
6. Mechanical move of `main.py` into `api/routes/*` plus `services/*` with **no behavior change** [A1].

**Gate:** all tests green, `docker compose up` healthy, OpenAPI diff shows only additions.

## Phase 2: Lineage as a first-class feature
1. Migration: `lineage_closure(tenant_id, ancestor_id, descendant_id, min_depth, path_count)` with PK `(ancestor_id, descendant_id)` and index `(descendant_id, min_depth)`; `UNIQUE(transformation_outputs.asset_id)` [L1, L3].
2. Benchmark the closure table against the existing recursive CTE on generated graphs (deep chain, wide fan-out of 100K frames, diamonds) and record the numbers in `docs/DATABASE_DESIGN.md`. **Decision is evidence-based**; the CTE stays as the rebuild and verification path.
3. `LineageService.register_transformation`: per-tenant `pg_advisory_xact_lock`, exact cycle check via closure, insert edges plus closure rows plus outbox in **one transaction** [L2].
4. Endpoints: `POST /assets/{id}/transformations` (atomic derived asset plus lineage, idempotent) [L4]; parents, children, ancestors and descendants with cursor pagination and depth filters; `GET /assets/{id}/lineage?direction=both&depth=N` bounded subgraph; `GET /transformations/{id}` (reproducibility record).
5. Closure rebuild command plus a consistency checker (edges versus closure) for operations.
6. Workers register derived assets through the same service (single code path) [W6].

**Gate:** property-style tests (random DAGs: closure equals the transitive closure of the edges; cycles are always rejected; concurrent A→B / B→A, exactly one succeeds); benchmark recorded.

## Phase 3: API contract and request-path performance
1. A generic, race-safe idempotency helper with request fingerprinting and TTL [A4].
2. `GET /api/v1/assets` with cursor pagination; one list envelope everywhere [A6].
3. Principal and quota caching (Redis plus an in-process LRU) [A2]; remove synchronous OpenSearch indexing from requests, so the outbox projects [A5].
4. Thread-pool / connection-pool alignment, a per-replica concurrency limiter returning `503 Retry-After`, `statement_timeout`; PgBouncer in Compose [A3].
5. Bounded dashboard queries and a background metrics collector [A7].
6. Search: metadata-key validation, a JSONB containment fallback, no per-request `ensure_index` [X4].
7. Write `docs/API.md` with examples generated from tests.

**Gate:** contract tests for every endpoint (status codes, error codes, pagination, tenant isolation, idempotency replay/mismatch).

## Phase 4: Storage and delivery
1. Upload verification: size equals declared and stays within the limit, otherwise delete and fail; optional SHA-256 verified by a worker (`verifying → available|failed`) [S1].
2. Session expiry plus an orphaned-upload reaper; an S3 lifecycle rule in `minio-init.sh` [S2].
3. Separate API/worker S3 clients with distinct timeouts; a circuit breaker with metrics [S3].
4. Correct range handling and RFC 6266 filenames; versioned, immutable CDN URLs (`/{object_key}?v={etag}`) [S4, X5].

**Gate:** integration tests against MinIO: declared-size mismatch rejected, range 206/416 behavior, presigned redirect for large objects, breaker opens and recovers.

## Phase 5: Background processing reliability
1. Visibility timeout above the task time limits; per-queue soft/hard limits; heartbeat column; stale-execution reaper [W1].
2. Error classification; retries only for transient errors with backoff and jitter; dead-letter state plus API plus requeue [W3].
3. Dispatcher with `FOR UPDATE SKIP LOCKED`, attempts/backoff, and dead-lettering of poisoned events [W5].
4. Graceful worker shutdown (warm shutdown; in-flight subprocess termination with grace).
5. Split `media_pipeline.py` into stage modules [W6].

**Gate:** resilience tests: kill a worker mid-job → reaper resumes; permanent error → DLQ after 1 attempt; transient error → retried; a duplicate delivery produces no duplicate lineage.

## Phase 6: Multi-tenancy and noisy-neighbour control [A8, A9, T1, W7]
1. Token-bucket rate limits (Lua) plus per-tenant in-flight limits; documented fail-open/fail-closed matrix.
2. Atomic quota reservations through a `tenant_usage` row.
3. Per-tenant worker slots (Redis semaphore with leases) for fair scheduling.
4. `tenant_enforcement` state machine (`normal → throttled → suspended → normal`), with thresholds and cool-down.
5. Scoped termination: subprocesses in their own process groups, registered in `workload_processes`; an enforcement agent per worker host signals **only** registered PGIDs of the offending tenant (SIGTERM → grace → SIGKILL). Fully audited.
6. Write `docs/SECURITY.md` and the multi-tenancy sections of `docs/DESIGN_DECISIONS.md`.

**Gate:** tests: a throttled tenant gets 429 while another tenant's throughput is unchanged; termination kills only the target tenant's process groups (verified with real subprocesses); audit rows written; automatic recovery.

## Phase 7: Frontend
1. Search results carry `preview_url`; no per-card preview calls [F1].
2. Asset browser: metadata filters, sort options, URL-synced filters, error and empty states, keyboard and screen-reader pass.
3. Lineage explorer: incremental expansion (parents/children), depth control, sibling clustering, edge detail panel, explicit ancestor/descendant toggles [F2].
4. Upload wizard: per-part retry with backoff, cancel, completion verification states.
5. Dashboard: queue depth, worker health, DLQ, throttled tenants, virtualized event list.
6. Vitest tests for the upload state machine, SSE parser and graph clustering.

**Gate:** `tsc`, `vite build`, vitest green; manual walkthrough of the four evaluator workflows with screenshots.

## Phase 8: Observability
1. OpenTelemetry tracing API → DB → Redis → S3 → Celery → worker, with an OTLP collector plus Jaeger in Compose.
2. Worker metrics endpoints; Postgres, Redis and queue exporters [W4].
3. Bounded label sets; an `unmatched` route label [O2].
4. Dashboards: API (availability, p50/p95/p99, errors), DB, Redis, S3, queues/DLQ, tenants; alert rules with runbook notes.
5. Write `docs/OBSERVABILITY.md`.

**Gate:** a trace for one upload → pipeline is visible end to end; every alert expression evaluates against real series (`promtool test rules`).

## Phase 9: Testing, performance and CI/CD
1. CI workflow (lint, types, unit, integration, frontend, image build, dependency audit) [D1].
2. k6 scenarios: 1K RPS baseline, 10K RPS spike, concurrent retrieval, large download (range), lineage queries on a large graph, tenant isolation under load.
3. Run on this machine and **record measured numbers** (hardware stated), plus a capacity model for reaching the targets in production.
4. Write `docs/TESTING.md`, `docs/SCALABILITY.md` and `docs/DEPLOYMENT.md` (expand/contract migrations, rollback, backup/restore, DR assumptions).

**Gate:** CI green; load-test results committed as data, not prose.

## Phase 10: Final review and documentation
1. Production-readiness review against the acceptance criteria.
2. `docs/ARCHITECTURE.md`, `docs/DESIGN_DECISIONS.md` and `docs/FINAL_IMPLEMENTATION_REPORT.md`, checked against the code (no feature documented that does not exist).
3. A design summary for the submission board (paraphrased; no assignment text, no organization names).

---

## Explicit non-goals and simplifications
- **No graph database.** PostgreSQL plus a closure table handles the expected depth and width; a graph store would add a second source of truth. Revisit only if measured traversal p95 exceeds the budget.
- **No Kafka.** The outbox plus Celery/Redis covers the event volume; documented as the first thing to change past ~5K jobs/s.
- **No microservices**, for the reasons above.
- **Kubernetes manifests** are kept valid and updated, but not exercised on a real cluster in this environment; this will be stated plainly.

## Risks
| Risk | Mitigation |
|---|---|
| Large refactor breaks working flows | Phase 0 characterization tests; mechanical moves are separate from behavior changes |
| Closure table write amplification on wide graphs | benchmark in Phase 2; derived assets per video are bounded by tenant frame quotas |
| Laptop cannot reach 10K RPS | report measured numbers honestly, plus a capacity model; never claim the target as achieved |
| Session length | `docs/PROGRESS.md` checkpoint after every gate |
