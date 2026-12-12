# Final Implementation Report

Branch `feature/production-hardening`. Nothing is committed; the owner reviews and commits.

This round closed the remaining production-readiness gaps (backend) and rebuilt the web console as a media operations console (frontend). Every number below comes from a run recorded in [`docs/evidence/`](evidence/README.md). Where a target was not reached, this report says so.

## Outcome against the requirements

| Requirement | Status | Evidence |
|---|---|---|
| Assets in S3, referenced by UUID | ✅ | presigned multipart upload and delivery; integration and end-to-end tests against MinIO |
| Lineage traversable in both directions | ✅ | closure table; `/ancestors`, `/descendants`, `/lineage`; property and concurrency tests; story, accessible tree and graph views in the console |
| Durable registration before success | ✅ | asset, transformation, closure rows and outbox in one transaction before 2xx; chaos runs lost no accepted job after the fix |
| Assets of 1 KB–10 GB | ✅ design, partially tested | adaptive multipart (≤ 10,000 parts); large-media integration tests (2-hour and 4K video, oversized images, crash and full-disk recovery). **No 10 GB end-to-end run** |
| Multi-tenancy and noisy-neighbour termination | ✅ | quotas, escalation, scoped process-group termination; worker caps held through every chaos scenario |
| 1K–10K req/s with spikes | ❌ **not demonstrated** | ladder on the test laptop: 300 req/s sustained; 1K failed (4.9% shed, p99 1.3 s); 10K failed (the in-VM generator could not issue it) |
| 99.9% availability | ⚠️ design; recovery measured | measured RTO 0.1–10.9 s for dependency faults, 0 errors after recovery, 0 duplicates; no long-running SLO period |
| Web console | ✅ | media operations console, WCAG 2.2 AA (automated), 71 component/unit tests, 29 end-to-end tests passing |

## Backend: per issue

### 1. P1: worker lease recovery
- **Problem:** a worker's slot (its admission against the tenant's job cap) could be held by a dead session or released twice. While Redis was down, a duplicate delivery could free the running attempt's slot.
- **Change:**
  - Slots are PostgreSQL advisory locks held on a dedicated AUTOCOMMIT connection, never `idle in transaction`.
  - A watchdog detects a lost session and raises `ReservationLost`, so the attempt stops and is re-queued rather than cancelled.
  - A crashed worker's slot is freed by the database immediately.
- **Tests:** `test_worker_admission.py` (11), covering:
  - the cap holding with Redis down for any length of time and under concurrent admission;
  - duplicate delivery and lost sessions;
  - crash release and cancellation;
  - per-tenant capacity, and pooled connections not leaking labels.

### 2. P2: legacy integrity verification
- **Problem:** 1,801 assets were registered before server-side hashing, with unverified checksums.
- **Change:** `python -m app.cli verify-integrity`, which is resumable, idempotent, safe to run concurrently and tenant-scoped. It has a dry-run mode, retries storage timeouts, and lists anything needing manual investigation.
- **Run on the live catalogue** (dry run and real run agree):

  | Outcome | Assets |
  |---|---|
  | verified | 90 |
  | baselined | 1,707 |
  | mismatched | 0 |
  | missing from storage | 4 (listed for investigation) |

- **Tests:** `test_integrity_audit.py` (10).

### 3. P2: JWT refresh rotation and revocation
- **Change:**
  - 15-minute access tokens that name their session.
  - Opaque rotating refresh tokens, stored only as hashes, with reuse detection that revokes the session.
  - Sessions expire after 24 h idle or 7 days absolute.
  - Browsers receive an `HttpOnly; Secure; SameSite=Strict` cookie with an `X-Requested-With` CSRF guard.
  - Logout, per-device sign-out (`DELETE /auth/sessions/{id}`, new this round), sign out everywhere, and revocation on password change or when a user is disabled.
- **Frontend:** silent refresh, shared across tabs; an Account & security page with the device list; an admin Users drawer.
- **Tests:**
  - `test_auth_sessions.py` (19);
  - component tests for the account page and the users drawer;
  - end-to-end: cookie flags, unreadable by scripts, a new tab signing in silently, one device signed out while the other stays in, and sign out everywhere ending a third browser's session.

### 4. P2: supply chain
- **Release workflow:** the image is built and pushed by digest, then gated before any deploy:
  - Trivy scan (no CRITICAL, no fixable HIGH);
  - SPDX SBOM, gated on completeness;
  - SLSA provenance and an SBOM attestation;
  - keyless cosign signature.
- **Deploy:** `scripts/deploy-verified.sh` verifies the signature and attestations, and deploys only `@sha256`-pinned images from allow-listed registries. Third-party images (PgBouncer) are digest-pinned. Actions are SHA-pinned.
- **Tests:** `test_supply_chain_policy.py` (14).
- **Limitation:** the workflow has not run against a real registry and cluster, so it is validated statically only.

### 5. P2: Playwright end-to-end
- **New `e2e/` suite:** 30 tests in 6 specs, run in the official Playwright image against the live stack.
- **Coverage:**
  - authentication and sessions;
  - assets: search, drawer, bulk delete, sort;
  - multipart uploads: interruption and resume, reload, expiry, duplicate completion, checksum failure;
  - processing with live events, and lineage by keyboard;
  - administration;
  - axe accessibility scans on every page in both themes.
- **Constraints met:** no sleeps, deterministic fixtures, run-scoped and cleaned-up data, and screenshots, video and trace on failure. It respects the production login throttle rather than relaxing it.
- **Result:** 29 passed, 1 skipped. The skip is the admin test, which needs platform-admin credentials; it is skipped, not passed.
- **It found three real defects:**
  - two WCAG violations;
  - a stale API image missing the per-device sign-out route (redeployed);
  - an expired upload offering an impossible Resume.

### 6. Chaos tests and RTO/RPO
- **Scenarios** (`tests/chaos/chaos.py`): PostgreSQL stopped, PostgreSQL frozen, PgBouncer restarted, Redis broker stopped, Redis cache stopped. Each runs under live traffic from two tenants while jobs are submitted.
- **The first run failed:**
  - What happened: 2 of 12 jobs were stranded after a database outage. A task that failed on its first database read was acknowledged (`acks_late`), so its message was lost.
  - Fix: database outages now re-schedule the task instead of acknowledging it, and a stalled-execution sweep re-dispatches work whose message vanished (only while its queue is empty).
  - Re-run: 12/12 completed, 0 duplicates. 3 new integration tests.
- **Measured:**
  - detection 0.4–3.2 s;
  - recovery (RTO) 0.1–10.9 s;
  - errors were explicit `503 db_unavailable` during the fault, 0% after recovery;
  - 0 duplicate completions in every scenario;
  - backlogs drained within 15 s of healing;
  - worker caps held.
- **RPO by component:** documented in [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md). It is 0 for committed data and for jobs (outbox). For volume loss in Compose it equals the backup interval: the new `scripts/db-backup.sh` dumps and proves the dump by restoring it, and its run matched every compared table count.

### 7. Large media and packaging
- **Large media:** `test_large_media.py` (11).
  - Covered: 2-hour video at short-video cost; bounded 4K renditions; pixel limits refused before decoding; decompression bombs; corrupt video.
  - Recovery: storage outage, worker crash and full scratch disk all retried without duplicate outputs.
- **Packaging:** `make package` refuses archives containing tokens or keys.
- **Memory exhaustion:** an earlier load run ended with an out-of-memory kill. Its details were not captured, and this report does not reconstruct them. The mitigations and the current state (no OOM kills, 0 restarts across 18 containers after all runs) are in DISASTER_RECOVERY.md.

### 8. Performance ladder

| Target req/s | Achieved | p50 | p95 | p99 | Errors | Dropped | Verdict |
|---|---|---|---|---|---|---|---|
| 300 | 300 | 1.1 ms | 8.0 ms | 70 ms | 0.00% | 10 | **sustained** |
| 1,000 | 928 | 2.3 ms | 495 ms | 1,322 ms | 4.87% | 4,323 | failed |
| 2,500 | 2,287 | 69 ms | 636 ms | 1,060 ms | 48.9% | 12,777 | failed |
| 5,000 | 4,150 | 31 ms | 575 ms | 1,073 ms | 80.6% | 50,249 | failed |
| 10,000 | 3,375 | 80 ms | 919 ms | 1,668 ms | 88.2% | 359,482 | failed |

- **Environment:** Apple M4 laptop, Docker Desktop with 10 vCPU. The load generator ran on the same VM as the stack and 49 other containers.
- **Failure mode:** every error was a deliberate `503 overloaded`. Nothing crashed, restarted or was OOM-killed.
- **10K req/s is not claimed.** It needs production-like hardware with separate load generators ([SCALABILITY.md](SCALABILITY.md)).

### Smaller changes this round
- **Asset sorting:** six orders, keyset-paged in OpenSearch and PostgreSQL. A cursor is bound to its sort; replaying it under another sort is `422 invalid_cursor`.
- Migration `0012`: a size index built `CONCURRENTLY`.
- Admin user listing and enable/disable endpoints.

### Found late: one refused search document kept the API down
- **How it surfaced:** restarting the console container also restarted `app-init`. Its bootstrap re-indexes every asset into OpenSearch, and it failed. The three API replicas depend on it, so they stayed down.
- **Cause 1 (producer):** full-length clips wrote `requested_duration_seconds = "full"`, but previews write a number. OpenSearch had typed the field as a number, so it refused every full-length clip. These assets were silently missing from search; the pipeline marked itself `search_degraded`.
- **Cause 2 (shared index):** metadata is free-form and every tenant shares one index. One tenant tagging `robot = 7` could make another tenant's `robot = arm-01` unsearchable.
- **Cause 3 (bootstrap):** any single refused document failed the whole bootstrap, and the error did not say which document or why.
- **Fix:**
  - Full-length clips write `null` there (`clip_mode` already says `full`).
  - The index sets `index.mapping.ignore_malformed`: a value of the wrong type is left out for that field only. This is a static setting, so the index moved to `media-assets-v5` (the documented procedure). PostgreSQL still keeps every value.
  - Bootstrap reports refused documents by id and error type, never values, and carries on.
- **Verified:**
  - all 2,013 live assets are indexed, the same count as PostgreSQL, including the one refused before;
  - 3 new unit tests;
  - the backend suite passes (170).

## Frontend: Media Operations Console

**Summary**
- Restyled to match the product's Figma design:
  - navy sidebar beside a light grey-green canvas, white bordered cards and a deep-green primary (`#0E5E3E`);
  - Verdana everywhere (a system font, so no font files ship); an 8 px grid;
  - light by default, with a matching dark theme.
- The first brief's violet palette was replaced by the Figma design. Contrast was recomputed from the new tokens: the lowest is 5.38:1.
- The restyle found and fixed four layout and accessibility defects:
  - run names pushing status badges out of the processing list;
  - the mobile breadcrumb running "WorkspaceAssets" together;
  - clipped captions in small thumbnails;
  - notifications that could cover a focused control (WCAG 2.4.11).
- Shell: sidebar (collapsible rail, mobile drawer), breadcrumbs, command palette, notifications, live indicator, theme toggle and user menu.
- Details: [FRONTEND.md](FRONTEND.md).

| Page | UX |
|---|---|
| Overview | KPIs and charts from real API data only |
| Assets | grid/list, filters, server-side sort, paging, checkbox selection, bulk process / copy IDs / CSV / delete, details drawer |
| Upload | guided multi-file flow (50 files × 10 GiB), profile cards adapted to each file kind, queueing; reload and resume; expiry detection |
| Processing | master–detail updated over SSE |
| Lineage | story, an accessible tree (keyboard, search), and a graph with zoom and pan |
| Architecture | three tabs, measured vs target |
| Account & security | profile, password, devices, per-device and global sign-out |
| Administration | workspaces, quotas, enforcement, users |

**New components and modules**
- Shell: `UserMenu`, breadcrumbs model.
- Session: `SessionActions` context and session API.
- Assets: bulk bar, `batch` (bounded concurrency and safe CSV).
- Upload: `uploadPlan`.
- Lineage: `LineageTree` and `treeModel`.
- Account: `AccountPage`; Administration: `WorkspaceUsersDrawer`.
- Status values for users, and a test harness.

**Accessibility**
- axe WCAG 2.2 AA on every page in both themes, run in the end-to-end suite: 0 violations after fixing the 2 it found.
- Contrast computed from the tokens: lowest 5.38:1 (muted text on the light canvas).
- WAI-ARIA tree, menu and dialog patterns; keyboard throughout.
- No manual screen-reader audit has been done.

**Performance**
- Per-page lazy chunks of 2.6–10.2 KB gzipped (React 43 KB).
- Virtualised asset list; cached search.

**Tests**
- 71 unit and component tests (was 25).
- 30 end-to-end tests.

**Limitations**
- Bulk actions are one API call per asset (3 at a time); there is no bulk endpoint.
- Chromium only in the end-to-end suite.

**API changes, all additive, each justified by a console feature**
- `sort` on asset listing and search (asset browser).
- `DELETE /auth/sessions/{id}` (device list).
- Admin users list and enable/disable (users drawer).

## Verification (2026-12-12)

| Check | Result |
|---|---|
| Backend tests (real PostgreSQL 16, Redis, MinIO, FFmpeg) | **184 passed, 0 failed, 0 skipped** (`evidence/tests/backend-junit.xml`) |
| ruff · mypy | clean · clean |
| Migrations 0011 → 0012: up, down, up, `alembic check` | no drift |
| Frontend tsc · ESLint · Vitest · production build | clean · 0 warnings · **71 passed** · pass |
| npm audit (console, e2e) | 0 vulnerabilities |
| End-to-end (Playwright, Chromium, live stack) | **29 passed, 1 skipped** (`evidence/tests/e2e-junit.xml`) |
| Chaos, 5 scenarios | pass after the fix; first run's failure kept as evidence |
| Backup restore drill | all 8 compared tables identical |
| Ladder 300 → 10K | 300 sustained; 1K and above failed |
| Containers after all runs | 18 of 18 up, 0 OOM kills, 0 restarts |

## Database and deployment changes
- **Migrations:**
  - `0011_auth_sessions` (new table);
  - `0012_asset_sort_index` (`CREATE INDEX CONCURRENTLY`, reversible).
  - Both are expand-only, so the previous image runs on the new schema.
- **Search index:**
  - `OPENSEARCH_INDEX` is now `media-assets-v5` (`ignore_malformed` mapping); `bootstrap` fills it from PostgreSQL.
  - The old `v4` index is kept for rollback; delete it once v5 is confirmed.
- **New settings:**
  - `STALLED_EXECUTION_SECONDS` (600);
  - `JWT_EXPIRATION_MINUTES` (15);
  - `REFRESH_SESSION_IDLE_HOURS` (24) and `REFRESH_SESSION_ABSOLUTE_HOURS` (168);
  - `REFRESH_REUSE_GRACE_SECONDS` (10).
- **Release:**
  - repository variable `IMAGE_REGISTRY`;
  - per environment, `DEPLOY_ENABLED` and `KUBECONFIG`;
  - production requires reviewers ([DEPLOYMENT.md](DEPLOYMENT.md)).
- **New scripts:** `scripts/db-backup.sh`, `e2e/run.sh`, `make e2e`, `make load-ladder`.

## Risks
1. **Throughput.** 1K req/s was not sustained on the test machine. Until the ladder passes on production-like hardware, the 1K–10K target is unproven and the capacity plan is an estimate.
2. **The release pipeline is unexercised.** It has never signed or deployed a real image.
3. **Single-host recovery only.** No zone failover, no PITR restore and no object-store outage were exercised.
4. **Administration end to end** runs only with platform-admin credentials, so this run skipped it.
5. **The end-to-end suite shares the load-test workspaces** when no admin credentials are given. Data is run-scoped and cleaned up, but it is not fully isolated.

## Score (self-assessment against the evaluation criteria)

| Area | Weight | Score | Why not full marks |
|---|---|---|---|
| Architecture | 20 | 18 | Sound modular monolith with outbox, queues and measured recovery; multi-node behaviour is designed, not exercised |
| Backend | 20 | 18 | All P1/P2 items closed with tests. The chaos run exposed a real job-loss bug late (now fixed and re-verified); the stale-image gap was caught by end-to-end tests, not by deployment checks |
| Database and lineage | 20 | 18 | Closure-table lineage, keyset sorting, concurrent-safe writes, integrity audit, a verified backup drill; no PITR exercise, no partitioning of event tables |
| Security | 15 | 13 | Rotating refresh tokens with reuse detection, CSRF guard, strict CSP, SBOM/signing/provenance gates, ZAP clean; no MFA, DAST not in CI, release signing never run for real |
| QA | 15 | 13 | 184 + 71 + 30 tests, chaos, ladder, accessibility scans, all with recorded evidence; admin end to end skipped here, Chromium only, no manual screen-reader audit |
| Infrastructure | 10 | 6 | Compose and Kubernetes manifests, digest-pinned and verified deploys, backup drill; the throughput target is **not met** on available hardware |
| **Total** | **100** | **86** | |

The biggest single gap is demonstrated throughput. It cannot be closed honestly on a laptop that hosts both the stack and the load generator.

## How to run
```bash
make env && make up        # http://localhost:3000
make test                  # backend (184)
make frontend-check        # frontend (71) + build
make e2e                   # end-to-end + accessibility (leave 5 min between runs)
python3 tests/chaos/chaos.py
make load-ladder
scripts/db-backup.sh
```
