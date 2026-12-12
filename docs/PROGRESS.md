# Progress Log

Branch: `feature/production-hardening` (not committed; the owner commits).

| Phase | Status | Verification |
|---|---|---|
| Audit | ✅ Done | `docs/CODEBASE_AUDIT.md` |
| Plan | ✅ Done | `docs/IMPLEMENTATION_PLAN.md` |
| 0 Safety net | ✅ Done | PostgreSQL/Redis/MinIO test stack; integration harness in `tests/conftest.py` |
| 1 Foundations | ✅ Done | modular backend; settings fail-fast; JSON logging; error taxonomy; split Redis; ruff clean |
| 2 Lineage | ✅ Done | closure table + advisory lock; concurrent-cycle and random-DAG property tests; benchmark recorded |
| 3 API and performance | ✅ Done | idempotency, keyset pagination, caches, replica concurrency limit, statement timeouts |
| 4 Storage and delivery | ✅ Done | size verification, upload expiry, circuit breaker, Range 206/416, delivery modes |
| 5 Processing reliability | ✅ Done | heartbeats + reaper, error classes, dead-letter, outbox backoff, process groups |
| 6 Multi-tenancy | ✅ Done | token bucket, in-flight caps, enforcement states, scoped termination (< 5 s) |
| 7 Frontend | ✅ Done | feature-sliced layout; 18 Vitest tests; ESLint 0 warnings; build; manual browser check |
| 8 Observability | ✅ Done | all 7 scrape targets up; 22 rules pass promtool; 2 generated dashboards |
| 9 Testing, performance, CI | ✅ Done | k6 smoke + load/spike/noisy-neighbour; GitHub Actions workflow; rolling-deploy check |
| 10 Final review and docs | ✅ Done | `docs/*.md`, `docs/FINAL_IMPLEMENTATION_REPORT.md` |

## Checkpoint log

### 2026-12-11: Audit
- Baseline backend tests (Docker image, SQLite): **18 passed, 1 skipped**.
- Frontend `npm run build` (tsc + vite): **passes**.

### 2026-12-11: Phases 0–6 (backend)
- `alembic upgrade head` → `downgrade 0003_frame_policy` → `upgrade head` → `alembic check`: no drift.
- pytest **50 passed** (unit + integration on real services); ruff clean.
- Defects found and fixed: JSONB `contains` compiled to `LIKE` on the portable type; process-group termination took about 12 s because of an unreaped zombie leader (now under 5 s); OpenSearch `multi_match` returned 400 on numeric metadata, which the PostgreSQL fallback silently hid; filenames were not tokenized for search (new analyzer, index v4).
- End-to-end smoke on the full Compose stack: upload → outbox → worker → 10 derivatives with lineage in 2.1 s; search via OpenSearch; Range 206; SSE.

### 2026-12-11: Phase 7 (frontend)
- Type-check, ESLint (0 warnings), Vitest **18 passed**, build; `npm audit --omit=dev`: 0 vulnerabilities.
- nginx container became unhealthy (IPv6 `localhost` vs IPv4-only listen); fixed.
- Browser check: overview, assets, lineage deep link, pipelines (SSE live), admin enforcement; no console errors.

### 2026-12-11: Phase 8 (observability)
- The API scrape targets were down: the mounted exporter redirected `/metrics` → `/metrics/` and its gzip was compressed a second time by `GZipMiddleware`. Replaced with a plain route plus a regression test.
- Availability recording rules returned "no data" when there were zero errors; fixed with `or vector(0)`.
- Every alert now links a runbook section in `docs/OBSERVABILITY.md`.

### 2026-12-11: Phase 9 (testing, performance, CI)
- k6 `smoke.js`: 100% checks, 0 failures. `load.js` steady 300 req/s plus a noisy tenant: 0 errors for the well-behaved tenant, GET p95 11 ms; the noisy tenant was auto-suspended with no 5xx.
- The first spike run failed with 69% errors: the gateway pinned replica IPs at startup (`no live upstreams` after recreation). Fixed with `resolve`, no retries of deliberate 503s, and aligned keep-alives.
- The dispatcher was still using the old index name after the v4 change (search empty under load); documented that every process must be recreated.
- Spike to 800 req/s: replicas shed with `503 overloaded` at about 600 req/s (laptop ceiling; documented as such).
- `pip-audit` found CVEs in FastAPI/Starlette, PyJWT, python-multipart, Pillow and OpenTelemetry; upgraded. No known vulnerabilities remain, and all tests and the end-to-end smoke pass on the new versions.
- mypy: 43 errors → 0 (including a variable reused for two different model types); added to CI.
- One shared backend image for all process types; `make rolling`: 789/789 requests succeeded during a full replica replacement.
- GitHub Actions: backend (lint, mypy, migrations, tests, audit, OpenAPI), frontend (typecheck, lint, test, build, audit), config (compose, promtool, kustomize, dashboards up to date), e2e (stack + k6 smoke).

### 2026-12-11: Phase 10 (docs)
- ARCHITECTURE, DATABASE_DESIGN, API, SCALABILITY, OBSERVABILITY, SECURITY, DEPLOYMENT, TESTING, DESIGN_DECISIONS, FINAL_IMPLEMENTATION_REPORT; README rewritten.
- Lineage benchmark (`tests/perf/bench_lineage.py`): closure 30–50× faster than a recursive CTE.

### 2026-12-11: Phase 11 (console redesign, security scan, load testing)
- The console was rebuilt on one design system:
  - One font (Verdana, a system font), light and dark themes, and Okabe–Ito status colours that always come with an icon and a label.
  - Generic inputs and buttons; info tooltips instead of descriptive text; progress and completion notifications; a command palette.
  - Strict layers (`app → features → entities → shared`), enforced by ESLint.
  - See [FRONTEND.md](FRONTEND.md).
- Responsive QA at 375, 768, 1024, 1280 and 1440 px: no horizontal overflow on any page. Tables become labelled cards on phones; a skip link and focus management were added.
- Security:
  - OWASP ZAP API scans (authenticated and unauthenticated) and a console baseline scan, with 0 failures.
  - The console gets a strict CSP and cross-origin isolation, and source maps are removed.
  - Forwarded client addresses are trusted only from the two proxies.
  - Concurrent deletes are now race-free.
- Load testing found two bottlenecks:
  - One uvicorn process per replica was limited by the GIL.
  - Synchronous stdout logging stalled request threads.

  Both were fixed and the effect measured (see [SCALABILITY.md](SCALABILITY.md#bottlenecks-found-by-load-testing-fixed-with-measurements)). Running k6 inside the Compose network removed artefacts from Docker Desktop's port forwarding.
