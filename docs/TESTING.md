# Testing

| Layer | Count | Runs against | Command |
|---|---|---|---|
| Backend unit | 43 | no services | `make test-unit` |
| Backend integration | 127 | **real** PostgreSQL 16, Redis, MinIO, FFmpeg (Compose test stack) | `make test` |
| Migrations | — | PostgreSQL | upgrade → downgrade → upgrade → `alembic check` (CI; done for 0011 and 0012 in this release) |
| Static | — | — | `make lint` (ruff, ESLint, tsc), `make typecheck` (mypy) |
| Frontend unit and component | 71 (17 files) | Vitest + jsdom + Testing Library | `cd frontend && npm test` |
| **End-to-end** | 30 (6 specs) | the running Compose stack in Chromium, Playwright 1.66 in Docker | `make e2e` |
| **Accessibility** | 16 of the 30 | axe-core, WCAG 2.0/2.1/2.2 A + AA, every page in both themes | part of `make e2e` |
| **Chaos** | 5 scenarios | the running stack under traffic | `python3 tests/chaos/chaos.py` |
| **Performance ladder** | 5 steps | the running stack | `make load-ladder` |
| Load smoke / spike / capacity | — | the running stack | `make load-smoke`, `make load-test`, `make load-capacity` |
| Backup restore drill | — | the running stack | `scripts/db-backup.sh` |

**Current results (2026-12-12)**

| Suite | Result |
|---|---|
| Backend | **184 passed, 0 failed, 0 skipped**; ruff and mypy clean |
| Frontend | **71 passed**; tsc clean; ESLint 0 warnings; production build passes |
| End-to-end | **29 passed, 1 skipped** (platform administration; needs platform-admin credentials, see below) |
| Chaos | all 5 scenarios pass after the fix the first run forced (below) |
| Ladder | 300 req/s sustained; 1K and above **not sustained** on the test laptop ([SCALABILITY.md](SCALABILITY.md#performance-ladder-300--10k-reqs-measured-2026-12-12)) |

Machine-readable reports are in [`docs/evidence/tests/`](evidence/tests/): `backend-junit.xml`, `frontend-junit.xml` and `e2e-junit.xml`. The backend and frontend suites run **in Docker**, so they need no local Python or Node install:

```bash
docker compose -f docker-compose.test.yml up -d --wait test-postgres test-redis test-minio
docker compose -f docker-compose.test.yml run --rm backend-tests        # full backend suite
docker compose build frontend                                           # tsc, ESLint, Vitest, production build
```

Running the tests on the host instead needs `pip install -r backend/requirements-dev.txt` and a fresh `npm ci` in `frontend/`. A copied `node_modules` does not work on another OS or CPU (Vite ships a native binary per platform), which is why release archives never include it.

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
- `shared/lib/batch.test.ts`: bounded concurrency, partial failure, and CSV quoting with a guard against spreadsheet formulas.
- `features/uploads/uploadPlan.test.ts`: file limits, de-duplication, kinds, and the profiles offered per kind.
- `features/lineage/treeModel.test.ts`: one item per path, cycle and budget guards, filtering with ancestors kept, flattening.
- Component tests (jsdom, Testing Library, a route-table fetch mock that can also emit SSE events):
  - `app/Shell.test.tsx` (7): navigation, sidebar rail persistence, palette, theme, breadcrumbs, user menu keyboard;
  - `AssetsPage` (7): filters, sort, selection, bulk process and delete with partial failure, CSV, empty and error states;
  - `UploadPage` (3);
  - `LineageTree` (3): keyboard and search;
  - `PipelinesPage` (4): live updates over SSE, empty and error states;
  - `AccountPage` (5): sessions, per-device and everywhere sign-out, password validation;
  - `WorkspaceUsersDrawer` (2): disable with confirmation, never yourself.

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

## End-to-end (Playwright)

`e2e/` is a separate package (`@playwright/test` 1.66, `@axe-core/playwright` 4.14, exact versions, `npm audit` 0) run by `e2e/run.sh` in the official Playwright image. It needs nothing installed on the host.

**The browser sees production origins.**
- The container joins the Compose network, and global setup relays `localhost:3000` → console and `localhost:9000` → object store.
- So the real CORS policy, CSP and `Secure` refresh cookie apply unchanged, with no test-only relaxation.
- The relay passes bytes through untouched, so presigned URL signatures stay valid.

**Rules the suite follows:**
- **No fixed sleeps.** Waiting is always on something observable: web-first assertions, `expect.poll`, `waitForResponse`.
- **Deterministic fixtures.**
  - Upload payloads are seeded pseudo-random bytes per test name, so a failure reproduces byte for byte.
  - The processing spec uses a real 3-second H.264 clip generated with the backend image's FFmpeg.
- **Isolated data.**
  - With `E2E_ADMIN_EMAIL` / `E2E_ADMIN_PASSWORD`, every run creates two fresh workspaces.
  - Otherwise it uses the two load-test workspaces, and every name carries a run id.
  - Every asset a test creates is deleted afterwards, pass or fail.
- **Failure evidence:** screenshot, video and trace for every failure; JUnit and an HTML report.
- **Respects the login throttle:**
  - The server allows 10 sign-ins per 5 minutes per address. Sessions are created once in global setup, one per parallel slot.
  - Each test hands the rotated refresh cookie to the next.
  - A run signs in 7 times, so leave 5 minutes between runs.

| Spec | Tests | What it proves |
|---|---|---|
| `auth` | 4 | Unknown account refused with a neutral message; refresh cookie is `HttpOnly; Secure; SameSite=Strict`, unreadable from scripts, and signs a new tab in silently; sign-out survives a reload; one device signed out on its own (the other stays in), then sign out everywhere ends a third browser's session at its next request |
| `uploads` | 5 | **Interruption:** the network drops after part 1, then resume sends only the missing parts (part 1 is never re-sent) and the stored size and SHA-256 match. **Reload:** the upload is offered again after a reload and finishes. **Expiry:** an expired session says so, hides Resume and offers Start again. Expiry is simulated by rewriting the status in that one response (the 24 h clock cannot move in an end-to-end run). **Duplicate completion:** same asset, same run, nothing started twice. **Checksum failure:** `409 upload_checksum_mismatch`, and the asset is never available |
| `processing-lineage` | 1 | A real video is processed to completion while the page only listens to the event stream. Every output appears in the "Produced from it" tree, which is expanded and navigated by keyboard only. Enter opens a child, whose "Made from" tree leads back to the source |
| `assets` | 2 | Metadata-filtered search, details drawer and deep link, breadcrumb, Escape, bulk delete with confirmation; sort sent to the server |
| `accessibility` | 16 | axe on 7 pages × 2 themes plus the sign-in screen (any violation fails); skip link, command palette and Escape by keyboard |
| `admin` | 2 | A workspace user never sees or reaches administration. **Skipped without platform-admin credentials:** disabling a user signs them out at once, and enabling lets them back in |

**Defects the end-to-end suite found (all fixed):**
1. Two WCAG violations: the search trigger's name did not contain its visible text, and the asset list role sat on the wrong element.
2. The running API image predated `DELETE /auth/sessions/{id}`, so the console's per-device sign-out failed with 404. The integration tests passed because they run the source directly.
3. An expired upload offered a Resume that could only fail, and an upload completed in another tab was re-sent instead of adopted.

## Chaos (`tests/chaos/chaos.py`)

Faults are injected into the running stack under read traffic from two tenants while processing jobs are submitted. Scenarios: PostgreSQL stopped, PostgreSQL frozen, PgBouncer restarted, Redis broker stopped, Redis cache stopped.

Each scenario measures:
- detection time and recovery time;
- the error rate before, during and after the fault;
- duplicate completions;
- whether every accepted job reaches a terminal state;
- queue and outbox backlog;
- per-tenant fairness and worker caps.

**The first run failed the PostgreSQL-outage scenario:** two jobs were lost to an acknowledged-but-failed delivery. Fixed with retry-not-ack plus a stalled-execution sweep; the re-run passed 12/12. Results and RTO/RPO: [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

## Not covered
- **Platform administration end to end** without platform-admin credentials. It is covered by integration tests (`test_auth_sessions.py`: disabling is immediate despite the principal cache; admins cannot disable themselves) and the admin drawer's component tests.
- **Throughput targets:** 1K–10K req/s on production-like hardware with separate load generators. The laptop ladder shows 300 req/s sustained and 1K not.
- **A manual screen-reader audit.**
- **Browsers other than Chromium.**
- **A 10 GB upload through the browser.** Large media are covered by integration tests (`test_large_media.py`: 2-hour and 4K video, oversized images, crashes mid-run, a full disk); multipart logic is size-independent.
- **Object-store outage and multi-node failover.**
