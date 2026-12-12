# Scalability and Performance

> **Status of the targets.** The design targets are 1K–10K requests/s with spikes and 99.9% availability. **Neither has been demonstrated.** What has been measured is listed below, together with the hardware it ran on. Everything else is a capacity plan, labelled as such.

## What was measured

**Environment:**
- Apple M4 laptop (10 cores, 16 GB) running Docker Desktop 28.0.4 with 10 vCPU and 12 GB for Linux (aarch64), shared with about 30 containers from other projects.
- The full Compose stack: 3 API replicas with **2 uvicorn processes each** (3 each from the throughput optimisation onwards), behind PgBouncer in transaction mode, plus PostgreSQL 16, Redis 7.4, OpenSearch, MinIO and the workers.
- Single runs, not repeated statistically: about 48 s for each closed-loop probe and 3–5 minutes for each open-model run. Repeat runs of the same probe on this machine differ by about 5%: for example 2,877 and 2,726 req/s for the same code on a warm stack.
- k6 runs **inside the Compose network** (`--network scalable-media-asset-server_default`, `BASE_URL=http://api-gateway:80`). Going through Docker Desktop's port forwarding instead adds its own latency spikes, measured at up to 1 s, which are an artefact of the laptop.

**Workload** (`tests/load/load.js`):
- 70% get by UUID, 20% search, 7% descendants, 3% delivery decision.
- Plus a **noisy tenant** sending 100 req/s against a 20 req/s quota. It requests the other tenant's assets, so each answer must be 404 or 429 (isolation) and never 200 or 5xx.
- Raw k6 summaries are in [`evidence/`](evidence/).

| Run | Offered / served | Well-behaved tenant errors | GET p50 / p95 | Search p95 | Lineage p95 | Noisy tenant |
|---|---|---|---|---|---|---|
| Steady: 300 req/s catalog + noisy, 2 min hold (`k6-local-steady-300rps.json`) | 367 req/s | **0.002%** (1 of 50,980) | 1.9 / 70 ms | 308 ms | 131 ms | 11,896 × 429, 0 × 200, **0 × 5xx** |
| Spike: ramp to 900 req/s, 2 min hold (`k6-local-spike-900rps.json`) | 753 offered, ~465 served | 31% (`503 overloaded`: replica load shedding) | 66 / 805 ms | 1.6 s | 986 ms | 12,471 × 429; shed like everyone else |
| **10K attempt**, through PgBouncer: 1K → 10K req/s, 2 min hold (`k6-local-10k-attempt.json`) | 10,000 targeted; k6 could only send ~2,600/s (3,830/s dropped, 2,859 VUs maxed); ~235/s answered 200 | 90.6% (`503 overloaded`) | 124 ms / 995 ms | 1.6 s | 1.4 s | 429s as designed; no 5xx other than shedding |

Smoke (`tests/load/smoke.js`, 5 VUs): every check passes with 0 failures; GET p95 is 14 ms.

**How to read this:**
- **300 req/s steady meets the availability target.** It passes the error threshold (< 0.1%) and the GET p95 threshold (< 100 ms), and the noisy neighbour is isolated: each of its 11,896 rejected requests was a 429, and it never saw another tenant's data. The GET **p99 < 250 ms threshold is not met** in this environment. The tail comes from stalls that hit every container at once (OpenSearch health checks stalled at the same moments as API requests), which points to the shared Docker VM rather than to one service. In a 1-minute run without the noisy tenant, GET p95 was 26 ms and p99 was under 250 ms.
- **About 465 req/s is the ceiling of this laptop deployment.** Above that, replicas hit their in-flight cap (64 per process) and **shed with `503 + Retry-After` instead of queueing**: 56,737 shed requests, no crashes, PostgreSQL at 41% CPU. The API processes were the busiest component (about 95% CPU per replica). This is the intended overload behaviour and the measured limit of 6 Python processes on a shared laptop, not of the design.
- **10K req/s was run and failed on this laptop.** The load generator itself could not offer more than ~2,600 req/s. The six API processes were pinned at about one core per replica and shed everything above their in-flight cap; OpenSearch used 2–3 cores, and PgBouncer under 10%. PostgreSQL was not the limit: through PgBouncer it saw a handful of server connections and no errors. The system degraded as designed (fast 503 + Retry-After, no crash, no data leak) but **10K req/s is not demonstrated**; it needs the production-sized API tier below and load generators on separate machines.
- Load generator, data tier and API compete for the same cores here, alongside about 30 unrelated containers.

### Throughput optimisation (profiled, then measured on the same laptop)

Closed-loop probe (`make load-capacity`, `tests/load/capacity.js`): 64 clients send the catalog mix back to back, so requests/s is what the stack actually serves. Each change was found with `py-spy` on a live API process under load, not guessed.

| Step | Served | Errors | p50 / p95 / p99 | Evidence |
|---|---|---|---|---|
| Before (PgBouncer, 2 processes x 3 replicas) | 860 req/s | 0% | 52 / 190 / 358 ms | `k6-capacity-before-64vu.json` |
| + one Redis round trip for admission, no per-checkout pre-ping, cheaper search + 2 s search micro-cache | 1,880 req/s | 0% | 27 / 70 / 127 ms | `k6-capacity-step1-64vu.json` |
| + async admission and lazy DB session (no worker-thread hops), verified-token cache, 3 processes per replica | **2,877 req/s** | 0% | 15 / 52 / 91 ms | `k6-capacity-after-64vu.json` |
| same, 128 clients | 2,764 req/s | 0% | 36 / 95 / 208 ms | `k6-capacity-after-128vu.json` |
| + server-side SHA-256 verification, version pinning, lease renewal (warm re-run) | 2,726 req/s | 0% | 17 / 51 / 84 ms | `k6-capacity-integrity-64vu.json` |

What the profiles showed, in order of cost:
1. **OpenSearch used 2.8 cores for 20% of the traffic**: fuzzy matching across every dynamic `metadata.*` field and three facet aggregations on every page. Fuzziness is now limited to names (metadata matches exactly), facets are computed for the first page only, and identical searches share a result for 2 s, which equals the index refresh interval, so no staleness is added. Any committed asset change bumps the tenant's search generation (a SQLAlchemy `after_commit` hook on asset outbox events, so no write path can forget it), and so does the indexer. OpenSearch fell to about 5% CPU.
2. **Three Redis round trips per request** (rate check, in-flight lease, release): the rate check and the lease are now one Lua script, and a request refused for concurrency no longer spends a rate token.
3. **About 20% of API CPU was thread hand-off**: five worker-thread hops per request from synchronous generator dependencies. Admission now runs on the event loop with an async Redis client, and the DB session is created without a hop and closed in a thread only if it used a connection.
4. **A `SELECT 1` pre-ping on every pool checkout** is off behind PgBouncer. A disconnect invalidates the pool, so at most one request per process fails after a pooler restart.
5. **JWT HMAC verification on every request**: verified tokens are cached per process until their own `exp`.

**Open-model run** (fixed arrival rate with the noisy tenant, `tests/load/load.js`): held **2,000 req/s for 60 s with 99.3% of catalog requests served** (read from k6's console output; that run's JSON summary was not kept, so reproduce it with `make load-test BASELINE_RPS=2000 SPIKE_RPS=2000` before relying on it), GET median 1.2 ms and p95 91 ms, with the machine under 40% CPU. The 0.7% refused (`503 overloaded`) cluster in a few seconds across every replica at once, mostly in the first two seconds as k6 jumped from 0 to 2,000/s against cold caches. This is the shared-VM stall pattern described above, so the < 0.1% error threshold is **not** met at 2,000 req/s here. A 2,000 to 2,500 req/s spike (`k6-local-spike-2500rps.json`) shed 26%.

### Bottlenecks found by load testing (fixed, with measurements)

All measured at 300 req/s with search in the mix:

| Finding | Evidence | Fix |
|---|---|---|
| One uvicorn process per replica is limited by the GIL | 1.5% shed, GET p95 244 ms → 0% shed, 43 ms | `WEB_CONCURRENCY=2` via `backend/serve-api.sh`. Prometheus metrics are aggregated across processes (`PROMETHEUS_MULTIPROC_DIR`). |
| Writing an access-log line to stdout per request stalls request threads | access logs off: GET p95 209 → 27 ms, 45 → 0 failures | Logs are written by a background thread from a bounded queue (`LOG_ASYNC`, lines dropped rather than blocking). Failures and slow requests are always logged; 10% of fast successes are sampled (`ACCESS_LOG_SAMPLE_RATE`). Metrics count every request. |
| OpenSearch query insights record every search | search-wide tail | Disabled in Compose (`search.insights.top_queries.*.enabled=false`). |
| Fuzzy search over `metadata.*` | 12.4 → 5.4 ms median per query | Prefix match on filename and object key alongside the fuzzy match (`_text_query`). |

### Lineage query cost (measured)
Closure-table reads are 0.1–2 ms even for 40,000 descendants, 30–50× faster than a recursive CTE. See [DATABASE_DESIGN.md](DATABASE_DESIGN.md#closure-table-vs-recursive-cte-measured).

### Earlier failure found by load testing (fixed)
The first spike run returned 69% errors. The cause was **not** the application: nginx had resolved replica IPs once at startup, and recreated replicas got new IPs, so every upstream looked dead (`no live upstreams`). The fix is to re-resolve upstreams through Docker DNS (`resolve`), stop retrying deliberate 503s on siblings (retrying amplifies overload), and set the keep-alive timeout below uvicorn's. A forced recreation of all three replicas under traffic now gives 30 of 30 requests answered 200.

## Performance ladder 300 → 10K req/s (measured 2026-12-12)

`make load-ladder` (`tests/load/ladder.js`): one open-model k6 run with fixed arrival-rate steps of 60 s each (20 s pause between) for one tenant's catalog read mix (70% get, 20% search, 7% lineage, 3% delivery) over 40 seeded assets.

**Environment** ([`evidence/ladder/environment.txt`](evidence/ladder/environment.txt)):
- Apple M4 (10 cores, 16 GB), Docker Desktop with 10 vCPU and 12 GB.
- The stack: 3 API replicas × 3 processes, PgBouncer, PostgreSQL 16, OpenSearch and Redis.
- The load generator runs on the **same VM**, sharing the CPUs with the stack and with containers of other projects (49 containers running).

**A step passes only if it sustains its target:** achieved throughput ≥ 95% of target, errors < 1%, p95 < 500 ms, p99 < 1 s, and dropped iterations ≤ 5%.

| Target | Achieved | p50 | p95 | p99 | Errors | Dropped iterations | Verdict |
|---|---|---|---|---|---|---|---|
| 300 req/s | 300 req/s | 1.1 ms | 8.0 ms | 70 ms | 0.00% | 10 | **sustained** |
| 1,000 req/s | 928 req/s | 2.3 ms | 495 ms | 1,322 ms | 4.87% | 4,323 | failed |
| 2,500 req/s | 2,287 req/s | 69 ms | 636 ms | 1,060 ms | 48.9% | 12,777 | failed |
| 5,000 req/s | 4,150 req/s | 31 ms | 575 ms | 1,073 ms | 80.6% | 50,249 | failed |
| 10,000 req/s | 3,375 req/s | 80 ms | 919 ms | 1,668 ms | 88.2% | 359,482 | failed |

"Achieved" counts every response, including the `503`s.

**Reading it honestly:**
- **On this machine, 300 req/s is sustained and 1,000 req/s is not.** At 1,000 req/s about 5% of requests were shed and the p99 rose to 1.3 s.
- **Every error was a deliberate `503 overloaded`** (replica concurrency limit, with `Retry-After`). The gateway saw only 200 and 503 during the run. No container crashed, restarted or was OOM-killed, and every service was healthy afterwards.
- **Successful responses peaked at about 1,170 req/s, at the 2.5K step** (2,287 × 51%). They fell to about 880/s at 1K, 800/s at 5K and 400/s at 10K, because the generator took CPU from the stack. The rest was shed rather than queued without bound.
- This is below the closed-loop capacity runs (about 2,700 req/s with 64 clients). Under an open arrival rate, short stalls push replicas into their concurrency limit, and they shed instead of absorbing a backlog.
- **10K req/s is not demonstrated.** Above about 4K req/s the single in-VM k6 instance could not even issue the load: 359,482 iterations were dropped at the 10K step. The generator and the stack competed for the same 10 vCPU.

Raw results: [`evidence/ladder/ladder-summary.json`](evidence/ladder/ladder-summary.json) and `ladder-run.log`.

## Capacity plan to 10K req/s (not yet validated)

| Lever | Where it is in the code | Expected effect |
|---|---|---|
| Horizontal API scaling | stateless replicas; `k8s/api.yaml` HPA on CPU | Throughput scales with cores until PostgreSQL or Redis is the limit. |
| Multiple uvicorn processes per container | `WEB_CONCURRENCY` (`serve-api.sh`); Compose runs 2, k8s runs 1 per pod and scales pods | Uses every core; each process has its own DB pool, so size `max_connections` (or PgBouncer) to processes × pool. |
| Read path avoids PostgreSQL | principal + asset cache in Redis with a 5 s in-process LRU, invalidated on write | A hot `GET /assets/{id}` touches no database. |
| Bytes bypass the API | presigned multipart upload and presigned/CDN download | The API serves metadata only; 10 GB transfers cost one small request. |
| Search off the database | OpenSearch projection via the outbox | Search load does not touch PostgreSQL. |
| Bounded queries | keyset pagination, statement timeouts, opt-in totals | No query grows with table size. |
| Overload protection | per-replica concurrency cap → 503, per-tenant token bucket and in-flight cap → 429 | Spikes degrade into fast rejections, not timeouts. |
| Connection pooling | **PgBouncer (transaction mode) in Compose and Kubernetes** for the API tier; workers, dispatcher and migrations connect directly | API processes × pool no longer multiplies PostgreSQL backends. Statement/lock/idle timeouts are database defaults (migration 0007) because startup options cannot pass a transaction pooler; session advisory locks are refused behind it (`DB_TRANSACTION_POOLER`). |
| Database scaling | Read replicas for lineage/search fallback; partition `job_events` by time | Next step when the database becomes the limit. |

**Rough sizing, to be validated:** after the throughput work, 9 API processes served about 2,700–2,900 req/s of the catalog mix with 0 errors, so about **300 req/s per process**, with PostgreSQL, Redis, OpenSearch, the workers and k6 on the same 10 vCPU. At half that per process, to leave headroom for spikes and for a real network between tiers, 10K req/s needs roughly **70 API processes** on dedicated cores. The shipped manifest allows 60 single-process pods (`maxReplicas: 60`, `WEB_CONCURRENCY=1`), so it would also need more replicas or 2 processes per pod, with PgBouncer (shipped) keeping PostgreSQL connections fixed. The open-model runs show the open question is not average throughput but short stalls that make the replicas shed load; only a run on dedicated hardware can show whether those stalls are this laptop or the design. Validating this needs a run on production-like hardware with the load generator on separate machines:

```bash
k6 run -e BASE_URL=https://staging.example -e BASELINE_RPS=1000 -e SPIKE_RPS=10000 \
       -e SMAS_ADMIN_EMAIL=... -e SMAS_ADMIN_PASSWORD=... tests/load/load.js
```

The thresholds in `load.js` (catalog error rate < 0.1%, GET p95 < 100 ms, p99 < 250 ms) are the pass criteria.

## Availability (99.9%) design

99.9% is about 43 minutes of downtime a month. The design removes single points of failure in the request path and measures the budget. It **does not yet demonstrate** 99.9%: that requires running in production with the SLO alerts below.

- **Redundancy:** at least 3 API replicas (PodDisruptionBudget), managed PostgreSQL with failover, S3 (11 nines of durability), a Redis broker with AOF.
- **Graceful degradation:** OpenSearch down → search falls back to PostgreSQL. Cache down → reads go to the database. Storage errors → a circuit breaker fails fast. Readiness is 503 **only** when PostgreSQL is down, so one slow dependency does not eject every replica.
- **Durable before ack:** registrations commit to PostgreSQL before 2xx; all downstream effects are replayable from the outbox.
- **Safe deploys:** expand/contract migrations, rolling updates, readiness gates, and a 60 s worker drain.
- **Measured SLO:** availability and latency SLIs as Prometheus recording rules; multi-window burn-rate alerts (14.4× fast, 6× slow). See [OBSERVABILITY.md](OBSERVABILITY.md).

## Large assets (1 KB–10 GB)

- Uploads: multipart with adaptive part size (8–64 MiB, ≤ 10,000 parts), parallel part PUTs directly to S3, resumable sessions, server-side size verification on completion, abandoned sessions aborted by the maintenance loop.
- Downloads: under 5 MiB, proxied with Range support; larger files use a presigned S3 URL; immutable versioned CDN URLs when a CDN is configured.
- Processing: sources over 2 GiB route to the `media-large` queue (own workers, longer time limits) and stream from S3 instead of downloading to local disk.
- S3 latency (50–200 ms) is kept off the metadata path: the API only signs URLs (no network call to S3); S3 round trips happen in clients and workers.

## Noisy-neighbour isolation

| Layer | Mechanism |
|---|---|
| Request rate | Per-tenant token bucket in Redis (`requests_per_second`, `burst`) → 429 `rate_limited` |
| Concurrency | Per-tenant in-flight cap → 429 `inflight_limited`; per-replica cap → 503 `overloaded`. Each request's lease lasts 90 s and is renewed every 30 s while the request runs, so a long download keeps counting and a crashed replica's leases are gone within 90 s. |
| Background work | Per-tenant concurrent-job quota held as renewable Redis leases; large sources on an isolated queue; workers prefetch 1. **If Redis is unreachable** the quota is enforced with that many PostgreSQL advisory locks per tenant (released automatically if a worker dies), and a job beyond the quota is re-queued. During the switch-over a tenant can briefly run up to twice its quota (jobs admitted through Redis keep running); it is never unbounded. `media_server_worker_slot_admissions_total{path="degraded"}` shows when this is in use. |
| Escalation | Violations within a window: `normal → throttled` (50) → `suspended` (500), with automatic cooldown; admins can throttle, suspend or restore manually with a reason (audited) |
| **Forced termination** | On suspension, the tenant's running executions are cancelled and **only that tenant's FFmpeg process groups** are signalled (SIGTERM, then SIGKILL after 10 s). An integration test asserts the victim job is aborted in under 5 s while another tenant's job on the same worker completes. |

The load test above shows this end to end: the noisy tenant was escalated to `suspended` by policy, and the well-behaved tenant saw 0 errors.
