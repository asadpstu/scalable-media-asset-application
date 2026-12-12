# Evidence

Raw outputs behind the numbers in [SCALABILITY.md](../SCALABILITY.md) and [TESTING.md](../TESTING.md). They are **recorded on one machine, not independently reproduced**. Each entry below says how to reproduce it.

**Machine:** Apple M4 laptop (10 cores, 16 GB); Docker Desktop 28.0.4 with 10 vCPU and 12 GB, shared with other projects' containers. k6 0.57 ran inside the Compose network.

**No secrets:** k6 summaries are exported without `setup_data`, which held the load tenants' bearer tokens. Earlier files were scrubbed the same way, and `make package` refuses to build an archive that contains a token.

## Test reports (`tests/`)
| File | What | Reproduce |
|---|---|---|
| `backend-junit.xml` | 170 backend tests (43 unit, 127 integration against PostgreSQL 16, Redis 7.4, MinIO and FFmpeg), 0 failed, 0 skipped | `docker compose -f docker-compose.test.yml run --rm backend-tests pytest --junitxml=…` |
| `frontend-junit.xml` | 71 Vitest tests in 17 files, 0 failed | `cd frontend && npx vitest run --reporter=junit` |
| `e2e-junit.xml` | 30 Playwright tests against the live stack (Chromium): 29 passed, 1 skipped (platform administration; needs platform-admin credentials) | `make e2e` |

## Load and capacity (k6 summaries)
Durations, rates and failure percentages are read from the files themselves. In the open-model runs, `http_req_failed` also counts the **noisy tenant's 404/429 answers, which are the intended outcome** (it requests another tenant's assets above its quota). Whether a run passed is decided by its per-scenario thresholds, not by that total.

| File | Model | Duration | Served | `http_req_failed` | Verdict |
|---|---|---|---|---|---|
| `k6-capacity-before-64vu.json` | closed loop, 64 clients | 47 s | 860 req/s | 0% | before optimisation |
| `k6-capacity-step1-64vu.json` | closed loop, 64 clients | 48 s | 1,880 req/s | 0% | |
| `k6-capacity-after-64vu.json` | closed loop, 64 clients | 48 s | 2,877 req/s | 0% | |
| `k6-capacity-after-128vu.json` | closed loop, 128 clients | 47 s | 2,764 req/s | 0% | |
| `k6-capacity-integrity-64vu.json` | closed loop, 64 clients | 48 s | 2,726 req/s | 0% | after the integrity changes (warm re-run) |
| `k6-local-steady-300rps.json` | open model, 300/s + noisy tenant | 173 s | 367 req/s | 19.0% | catalog thresholds passed |
| `k6-local-spike-900rps.json` | open model, spike to 900/s | 244 s | 753 req/s | 37.7% | **failed** (latency during the spike) |
| `k6-local-spike-2500rps.json` | open model, spike to 2,500/s | 168 s | 2,145 req/s | 28.4% | **failed**: catalog requests shed with `503 overloaded` |
| `k6-local-10k-attempt.json` | open model, target 10,000/s | 275 s | 2,590 req/s | 91.0% | **failed**: k6 offered only about 2,600/s; most requests shed |
| `k6-local-run.json` | first ramp/spike run, before later fixes | 142 s | 630 req/s | 25.4% | kept for history |

Closed loop (`make load-capacity VUS=64 DURATION=60s`) measures what the stack serves. Open model (`make load-test …`) measures whether it keeps up with a fixed arrival rate. **10,000 req/s has not been demonstrated**: on this machine the load generator and the stack share the same 10 vCPU.

`lineage-benchmark.md`: lineage query cost on PostgreSQL (`python -m tests.perf.bench_lineage`).

## Chaos (`chaos/`)
| File | What |
|---|---|
| `chaos-report.json`, `chaos-run.log` | all five fault scenarios. **postgres-outage failed**: 2 of 12 jobs were stranded (fixed; see DISASTER_RECOVERY.md) |
| `chaos-postgres-outage-rerun.json`, `.log` | postgres-outage after the fix: 12 of 12 jobs completed, 0 duplicates |

Reproduce: `python3 tests/chaos/chaos.py [scenario …] --report <file>` against `make up`.

## Integrity (`integrity/`)
`legacy-verification-dry-run.json` and `legacy-verification-run.json`: the legacy checksum audit over the 1,801 assets registered before server-side hashing.

| Outcome | Assets |
|---|---|
| verified | 90 |
| baselined | 1,707 |
| mismatched | 0 |
| missing from storage | 4 (listed for manual investigation) |

The dry run and the real run agree. Reproduce: `docker compose exec backend-1 python -m app.cli verify-integrity --help`.

## Backup (`backup/`)
`restore-drill-*.txt`: `scripts/db-backup.sh` output. The dump was restored into a scratch database and its row counts matched the live database for every compared table.

## Performance ladder (`ladder/`)
| File | What |
|---|---|
| `environment.txt` | the machine, Docker resources, replica and process counts, and the fact that k6 ran on the same VM |
| `ladder-summary.json` | k6 summary per step: latency percentiles, failures, dropped iterations, thresholds |
| `ladder-run.log` | the console log of the run |

Result: 300 req/s sustained; 1K, 2.5K, 5K and 10K req/s **not sustained**. Every error was a deliberate `503 overloaded`. See [SCALABILITY.md](../SCALABILITY.md).

Reproduce: `make load-ladder` (optionally `STEPS=300,1000 STEP_DURATION=120s`).
