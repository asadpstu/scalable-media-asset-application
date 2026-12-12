# Final Implementation Report

Branch `feature/production-hardening`, version 4.0.0. Nothing is committed; the owner reviews and commits.

## Outcome

| Requirement | Status | Evidence |
|---|---|---|
| Assets in S3, referenced by UUID | ✅ | `assets` table; presigned multipart upload and delivery; integration tests against MinIO |
| Lineage traversable in both directions | ✅ | closure table; `/ancestors`, `/descendants`, `/lineage?direction=both`; property and concurrency tests; benchmark (30–50× faster than a CTE) |
| Durable registration before success | ✅ | asset + transformation + closure + outbox in one transaction before 2xx; outbox replay |
| Assets of 1 KB–10 GB | ✅ design, partially tested | adaptive multipart (≤ 10,000 parts), size verification, large-source queue + streaming; tested with small parts, **no 10 GB end-to-end run** |
| S3 latency 50–200 ms off the hot path | ✅ | the API only signs URLs; bytes go client ↔ S3 |
| Multi-tenancy + noisy-neighbour termination | ✅ | rate/in-flight/job quotas, escalation, process-group termination (< 5 s, bystander unaffected); load test: noisy tenant suspended, other tenant 0 errors |
| 1K–10K req/s with spikes | ⚠️ **target, not demonstrated** | laptop: 300 req/s clean (GET p95 11 ms); sheds at about 600 req/s by design; capacity plan in SCALABILITY.md |
| 99.9% availability | ⚠️ **design, not demonstrated** | redundancy, degradation paths, zero-downtime rolling deploy (789/789), SLO burn-rate alerts |
| Web console (browser 100K+, lineage graph, chunked upload, live dashboard) | ✅ | feature-sliced React app; keyset paging; SSE with resume; resumable uploads; 18 unit tests; manual browser check |
| Design doc, diagram, 5–8 endpoints, 3–5 tables + lineage query | ✅ | ARCHITECTURE.md (Mermaid), API.md (8 core), DATABASE_DESIGN.md (4 core tables + queries) |

## What changed

**Backend.** The flat `app/*.py` modules were replaced by `api/` (routers per domain, deps, middleware, errors), `core/`, `db/`, `models/`, `schemas/`, `services/`, `infra/`, `processing/`, `workers/` and `cli/`. Additions:
- closure-table lineage with a per-tenant advisory lock and exact cycle check;
- idempotency records with request fingerprints;
- keyset pagination;
- principal and asset caches with generation-based lineage cache invalidation;
- replica concurrency limit and per-tenant token bucket / in-flight caps;
- enforcement states with scoped process-group termination;
- outbox dispatcher with backoff and dead-lettering;
- maintenance loop (reaper, upload expiry, idempotency purge, gauges);
- S3 circuit breaker; Range delivery; RFC 9457 errors;
- structured logging with redaction; OpenTelemetry;
- CLI for preflight, bootstrap, closure rebuild/verify, usage reconciliation and outbox replay;
- migrations 0004–0005 (expand/contract).

**Frontend.** Feature-sliced `app / features / entities / shared` layout:
- typed API client with problem parsing and Retry-After-aware retries;
- testable multipart upload engine (resume, retry, abort siblings);
- SSE parser with `Last-Event-ID` resume;
- lineage layout by server depth;
- admin quota and enforcement UI;
- strict TypeScript, ESLint (no `localStorage`), Vitest;
- multi-stage Docker build that runs all gates; hardened nginx.

**Infrastructure.**
- One shared backend image; split Redis (cache / broker); dispatcher and maintenance services with health checks.
- Gateway re-resolves replicas and does not retry deliberate 503s; `make rolling` for zero-downtime rebuilds.
- Prometheus scrapes all 7 targets; 6 SLO recording rules and 16 alerts with runbooks; 2 Grafana dashboards generated from code.
- Kubernetes: maintenance Deployment, migration Job, updated worker commands and probes.
- k6 smoke and load profiles; GitHub Actions CI.

**Docs.** ARCHITECTURE, DATABASE_DESIGN, API, SCALABILITY, OBSERVABILITY, SECURITY, DEPLOYMENT, TESTING, DESIGN_DECISIONS, PROGRESS, and this report.

## Verification (latest run, 2026-12-12)

| Check | Result |
|---|---|
| Backend tests (unit + integration on PostgreSQL/Redis/MinIO/FFmpeg) | **94 passed, 0 skipped** (`docs/evidence/tests/backend-junit.xml`) |
| ruff · mypy | clean · clean (78 source files, whole app) |
| Migrations up → down → up, `alembic check` | no drift |
| pip-audit | no known vulnerabilities |
| Frontend typecheck · ESLint · Vitest · production build (in Docker) | pass · 0 warnings · **22 passed** · pass |
| npm audit (production deps) | 0 vulnerabilities (7 moderate in dev tooling only) |
| promtool rules/config · kustomize render · workflow YAML | pass |
| Full stack end-to-end smoke | upload → 10 derivatives with lineage in 2.1 s; search; Range; SSE |
| k6 smoke | 100% checks, 0 failed requests |
| k6 steady 300 req/s + noisy tenant (in-network) | 1 error in 50,980 (0.002%); GET p95 70 ms; noisy tenant only 404/429, never 200 or 5xx |
| k6 spike to 900 req/s | about 465 req/s served; the rest shed as `503 overloaded`, no crashes (laptop ceiling) |
| OWASP ZAP: API (authenticated and unauthenticated), console baseline | 0 failures, 0 warnings on the API; 2 informational on the console |
| Rolling replica replacement under traffic | 789/789 successful |
| Closed-loop capacity, 64 clients (after the integrity changes) | 2,726 req/s, 0 errors, p95 51 ms (`k6-capacity-integrity-64vu.json`) |
| Release archive (`make package`) | `.env` and `node_modules` excluded; no token, private key or cloud key in any packaged file |

## Defects found by verification (all fixed)
1. JSONB containment compiled to `LIKE` on the portable column type.
2. Process-group termination took about 12 s (unreaped zombie leader); now under 5 s.
3. OpenSearch queries failed on numeric metadata and the fallback hid it; filenames were not tokenized.
4. The Prometheus API target was down: `/metrics` redirect plus double gzip.
5. Availability recording rules returned no data when there were no errors.
6. The gateway pinned replica IPs, so replacing replicas caused a total outage.
7. A stale index name in long-running processes after a config change.
8. Vulnerable dependency versions (FastAPI/Starlette, PyJWT, python-multipart, Pillow, OpenTelemetry).
9. 43 static type errors, including one variable reused for two model types.
10. Each backend service built its own image, so replicas could run different code.
11. Source maps were served publicly; `X-Forwarded-For` was trusted from any peer, so the login throttle could be bypassed.
12. Concurrent deletes of one asset could release its storage twice (now one guarded `UPDATE`).
13. Under load: one uvicorn process per replica was limited by the GIL, and synchronous stdout logging stalled request threads (now 2 processes per replica, logging through a bounded background queue, and access logs sampled for fast successes).
14. **Review findings (fixed):** bearer tokens in k6 evidence files (scrubbed, and k6 no longer exports them); client-declared SHA-256 stored without being checked (the server now hashes the bytes for uploads and registration); reads ignored the recorded object version; worker admission had no tenant limit while Redis was down (now PostgreSQL slot locks); in-flight request leases were not renewed.
15. **Found while fixing those:** worker lock connections sat `idle in transaction`, so the database's 30 s idle timeout would have ended them and silently released the per-execution lock mid-job (now autocommit). A failed or cancelled run marked the source `available` even when its checksum had just failed (now it stays `failed`, and unverified sources stay `verifying`).

## Outstanding work
- **Prove the targets:** run `tests/load/load.js` at 1K → 10K req/s on production-like infrastructure (separate load generators, managed PostgreSQL + PgBouncer); run the SLO for a period before claiming 99.9%.
- A 10 GB upload and processing run end to end.
- Playwright browser tests for the console; chaos tests (kill PostgreSQL or Redis under load).
- Refresh tokens / revocation; container image scanning in CI.
- Assets registered before migration `0008` keep `checksum_verified_at = null` unless processing had already hashed them (9 of 1,810 in the local catalogue). Running an `integrity_check` over the older ones would verify them.
- ~~PgBouncer in Compose and Kubernetes~~ shipped (transaction mode, API tier only).
- Partition `job_events` / `audit_events` by time once volume requires it.

## How to run
```bash
make env && make up        # http://localhost:3000
make test                  # backend
make frontend-check        # frontend
SMAS_ADMIN_EMAIL=... SMAS_ADMIN_PASSWORD=... make load-smoke
```
