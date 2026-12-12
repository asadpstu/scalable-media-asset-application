# Disaster recovery

What fails, how fast it is noticed, how long recovery takes, and what can be lost. Recovery times below are **measured** by fault injection (`tests/chaos/chaos.py`) against the Compose stack on one laptop (Apple M4, Docker Desktop with 10 vCPU and 12 GB). Raw results: [`docs/evidence/chaos/`](evidence/chaos/). Recovery points are **derived from the durability settings** (named per row); none was measured by destroying a disk.

## Measured: dependency faults under live traffic

Each scenario runs read traffic from two tenants (3 threads each) and submits 3 processing jobs per tenant per phase, then injects the fault for 20 s (34 s for the freeze) and heals it.

- **Detection:** time from fault to `/health/ready` reporting not-ready or degraded.
- **Recovery (RTO):** time from heal to ready again, with 5 s of error-free traffic.

| Fault | Detection | Recovery (RTO) | Errors during fault | Errors after recovery | Jobs (accepted → completed) | Duplicates | Backlog peak → drained after heal |
|---|---|---|---|---|---|---|---|
| PostgreSQL stopped | 0.58 s | **10.9 s** | 84% (`503 db_unavailable`) | 0% | 12 → 12 | 0 | queue 4, outbox 3 → 2.4 s |
| PostgreSQL frozen (`docker pause`) | 3.24 s | **0.24 s** | 31% | 0% | 12 → 12 | 0 | queue 4, outbox 2 → 4.7 s |
| PgBouncer restarted | 1.59 s | **1.0 s** | 26% | 0% | 12 → 12 | 0 | queue 4, outbox 4 → 0.5 s |
| Redis broker stopped | not reported (reads unaffected) | **0.1 s** | 0% | 0% | 18 → 18 | 0 | queue 9, outbox 7 → 14.8 s |
| Redis cache stopped | 0.42 s | **0.47 s** | 0% | 0% | 18 → 18 | 0 | queue 6, outbox 2 → 0.9 s |

**Errors are explicit, never silent.** During a database fault the API answers `503` problem responses with `code: db_unavailable` and `Retry-After`; it does not hang and does not return partial data. Job submissions in that window are refused the same way (6 refusals per database scenario, all `503 db_unavailable`), so a client knows to retry. Every accepted job reached a terminal state exactly once.

**Fairness and caps held.** Neither tenant exceeded its worker cap (peak 2 of 4 concurrent jobs). After the PostgreSQL outage the two tenants' p50 job completion was 2.9 s and 33.3 s (max 41 s), because one tenant's jobs were queued behind the outage. Both drained within a minute of the heal.

### What the first run found: lost jobs after a database outage

The first full run **failed** the PostgreSQL-outage scenario: 2 of 12 accepted jobs were still `queued` 318 s after the heal (`chaos-report.json`, kept as evidence). Cause: a worker received the task while the database was down, and the task's first read raised. With `acks_late`, Celery acknowledged a message whose task raised, so the message was gone and nothing would ever run it again.

Two fixes, each with an integration test (`test_workers.py`):

1. **No acknowledgement on a database outage.** `process_media_pipeline` recognises database unavailability (`OperationalError`, `psycopg` connection errors, `DBAPIError` with `connection_invalidated`) and calls `self.retry` with capped, jittered backoff (5 s doubling to 60 s). The message is re-delivered instead of acknowledged.
2. **Stalled-execution sweep.** `maintenance` re-dispatches executions still `queued`/`retrying` after `STALLED_EXECUTION_SECONDS` (default 600 s) with no progress event and no pending outbox event. It does this only while that broker queue is empty, so it never duplicates a message that is merely waiting. The sweep holds an advisory lock, records a `pipeline.redispatched` job event, and re-dispatches through the outbox. A duplicate delivery is harmless anyway, because execution admission takes a PostgreSQL advisory lock per execution.

Re-run after the fix (`chaos-postgres-outage-rerun.json`): **12 of 12 jobs completed** 24.6 s after the heal, 0 duplicates. The two jobs stranded by the first run were recovered by the sweep and completed once each.

### Memory exhaustion (OOM)

An earlier load run in this work ended with an out-of-memory kill. Its details (which process, which job, how large) were not saved with the evidence, so this document does not reconstruct them. What is in place against it, and what was checked:

- **Containment.** Each worker container has a memory limit (`WORKER_MEM_LIMIT` 4 GiB, `LARGE_WORKER_MEM_LIMIT` 6 GiB). A runaway FFmpeg job is therefore killed inside its own container, not by the host's OOM killer picking an arbitrary victim such as PostgreSQL. Each Celery child is also recycled above `WORKER_MAX_MEMORY_PER_CHILD_MB`.
- **Prevention.** Frame-extraction cardinality is computed before FFmpeg starts. Dense policies are refused, or routed to the `media-large` queue (`test_frame_lineage_persistence.py`). Very large images are refused by Pillow's decompression-bomb limit (`test_large_media.py`).
- **Recovery.** A killed job stops heartbeating. The reaper re-queues it, and the `StaleExecutionsReaped` alert fires if that repeats (a job that keeps dying is surfaced, not retried silently forever).
- **Checked:** after the chaos runs, the end-to-end runs and the load ladder in this release, `docker inspect` reports `OOMKilled=false` and 0 restarts for every one of the 18 containers.

## Search index rebuild (found by a restart)
OpenSearch is a projection of PostgreSQL. A restart showed that one document of the wrong type made `bootstrap` fail, which kept every API replica down. Bootstrap now indexes everything it can, reports refused documents by id and error type, and lets the API start. The index also ignores metadata values of the wrong type instead of refusing the document ([FINAL_IMPLEMENTATION_REPORT.md](FINAL_IMPLEMENTATION_REPORT.md#found-late-one-refused-search-document-kept-the-api-down)).

To rebuild search from scratch, set a new `OPENSEARCH_INDEX` and run `bootstrap`. Searches fall back to PostgreSQL until it finishes. After this rebuild, the index held all 2,013 live assets, the same count as PostgreSQL.

## Recovery points (RPO) by component

| Component | What is lost on its failure | RPO | Why |
|---|---|---|---|
| PostgreSQL, process crash or restart | nothing committed | **0** | `fsync` and `synchronous_commit` are on (PostgreSQL defaults, not overridden); the chaos stop and restart lost no accepted job or asset |
| PostgreSQL, volume lost (Compose) | writes since the last `scripts/db-backup.sh` | **= backup interval** | logical dump plus a mandatory restore drill; schedule it (e.g. hourly cron) to set the RPO. No WAL archiving in Compose |
| PostgreSQL, production | writes since the last archived WAL segment | **≤ 5 min** (managed PITR) | expected deployment: managed PostgreSQL with continuous WAL archiving / point-in-time recovery and a synchronous standby (see DEPLOYMENT.md). Not exercised here |
| Redis broker | up to 1 s of queued messages (`appendfsync everysec`) | **0 jobs** | every dispatch is first committed to the PostgreSQL outbox; undelivered events are re-sent by the dispatcher, and stranded executions by the stalled sweep |
| Redis cache | rate-limit windows, search micro-cache, revocation hints | none needed | no persistence by design. Rate limiting falls back to in-process budgets (each process takes `1/RATE_LIMIT_FALLBACK_PROCESSES` of a tenant's budget) and the worker cap to PostgreSQL slot locks; token revocation is authoritative in PostgreSQL, and Redis only carries a published hint that maintenance re-publishes |
| OpenSearch | the index | **0** (rebuildable) | derived data. `python -m app.cli bootstrap` recreates and re-indexes it from PostgreSQL, and search falls back to PostgreSQL meanwhile |
| Object storage | objects | **0** for registered assets | the bucket is versioned and each asset row pins its `versionId`, so an overwrite or delete of a key does not lose the catalogued bytes. Bucket loss needs provider-side replication (not configured locally) |

## Restore drill

`scripts/db-backup.sh` was run against the live stack on 2026-12-12. It produced a 1.7 MB dump of 1,970 assets, 1,540 transformations and 3,850 closure rows. Restored into a scratch database, every compared table matched the live counts exactly, and the scratch database was dropped afterwards ([`evidence/backup/`](evidence/backup/)). The drill is part of the script, so a dump that cannot be restored fails the backup.

## Restore procedure

1. **Stop writers:** scale the API, dispatcher, maintenance and workers to zero (`docker compose stop backend-1 backend-2 backend-3 pipeline-dispatcher maintenance worker-media worker-large`).
2. **Restore PostgreSQL:** production uses the provider's PITR to a new instance and then repoints `DATABASE_URL`. Compose restores the latest verified dump: `pg_restore --clean --if-exists -d media_assets < backups/<stamp>.dump`.
3. **Migrate forward:** `docker compose run --rm app-init`, which runs preflight, `alembic upgrade head`, bucket and index bootstrap, and a re-index.
4. **Verify integrity before taking traffic:**
   - `make reconcile` (lineage closure equals its edges; tenant usage counters equal stored bytes);
   - `python -m app.cli verify-integrity` (hashes the stored bytes of assets not yet verified, resumably, and fails any whose bytes differ from the catalogued checksum).
5. **Start writers.** Outbox events committed before the failure are delivered. Executions without a live message are re-dispatched by the stalled sweep within `STALLED_EXECUTION_SECONDS`.

## Reproduce

```bash
make up
python3 tests/chaos/chaos.py --report docs/evidence/chaos/chaos-report.json   # all five scenarios, about 10 minutes
scripts/db-backup.sh                                                                       # dump + restore drill
```

## Not covered

- Loss of a whole host or availability zone. Compose is single-host; the Kubernetes manifests spread replicas, but no multi-node failover was run.
- An actual PITR restore on a managed database: the ≤ 5 min RPO is the provider's contract, not a measurement.
- Object-store failure. MinIO was not killed in the chaos runs; uploads in progress would fail and resume (covered by the end-to-end interruption tests), but a bucket outage was not measured.
