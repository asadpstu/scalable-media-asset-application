# Observability

| Signal | Implementation | Where |
|---|---|---|
| Metrics | `prometheus_client`; the API serves `/metrics`; workers use multiprocess mode; dispatcher, maintenance and workers serve `:9100/metrics` | Prometheus `localhost:9090` |
| Dashboards | Generated from code: `infrastructure/grafana/generate_dashboards.py` → 2 dashboards, 43 panels | Grafana `localhost:3001` |
| Alerts | 6 recording rules + 16 alerts in `infrastructure/prometheus-alerts.yml` (validated by `promtool` in CI) | Alertmanager `localhost:9093` |
| Logs | Structured JSON, one access line per request with `request_id`, tenant, route template, status and duration; secrets redacted | `docker compose logs` |
| Traces | OpenTelemetry (FastAPI, SQLAlchemy, Redis, botocore, Celery), OTLP/HTTP export, 10% sampling; off by default (`OTEL_ENABLED`) | any OTLP collector |
| Health | `/health/live` (process up) and `/health/ready` (each dependency with latency; 503 only if PostgreSQL is down); `/system/status` for the console | |

Every request gets an `X-Request-ID`, which appears in the response, the access log, error bodies (`request_id`) and trace attributes, so one ID links a user report to the logs and the trace.

## Service level objectives

| SLI | Objective | Recording rule |
|---|---|---|
| Availability: non-5xx share of API requests (health and metrics excluded) | 99.9% over 30 days | `1 - media:http_errors:ratio_rate{5m,30m,1h,6h}` |
| Metadata read latency: `GET /assets/{id}` p99 | < 250 ms | `media:http_latency_p99:5m` |

Error ratios use `or vector(0)`, so a period with no errors reads as 100% availability instead of "no data".

## Dashboards

- **Media Server — Service Overview:** availability, request rate, p99, load shedding, replicas up, budget burn; traffic by status; latency percentiles and p99 by route; in-flight requests per replica; database pool and query latency; cache hit ratio; lineage and search latency; delivery decisions; S3 latency, errors and circuit breaker; upload throughput; dependency health.
- **Media Server — Pipelines & Tenancy:** outbox pending/age/dead; dead-lettered and reaped executions; queue depth; outcomes, stage duration, retries by reason; frame policy; tenants throttled/suspended; worker slots; top rejected tenants; enforcement actions; upload failures.

To regenerate after editing the generator (CI fails if the committed JSON is stale):
```bash
python3 infrastructure/grafana/generate_dashboards.py
```

## Runbooks

### Error budget burn
`ErrorBudgetFastBurn` (14.4× for 1 h and 5 m: about 2% of the monthly budget per hour; page) and `ErrorBudgetSlowBurn` (6× over 6 h and 30 m; ticket).
1. On the overview dashboard, check *Requests by status class* and *p99 by route* to find the failing route.
2. Look for 5xx `code`s in the logs: `docker compose logs backend-1 | grep '"status":5'`.
3. `dependency_unavailable` → see [Dependency unhealthy](#dependency-unhealthy). `overloaded` → see [Load shedding](#load-shedding).
4. If it started with a deploy, roll back; migrations are expand/contract, so the previous image is compatible.

### API replicas down
`MediaApiReplicaBudgetLow` (fewer than 2 replicas scraped). Check `docker compose ps` / `kubectl get pods`, the readiness logs and the last deploy. The gateway re-resolves replicas, so recovered pods receive traffic without a gateway restart.

### Latency
`MetadataReadLatencyHigh`. Check the cache hit ratio (a cold or evicting Redis cache), the database pool, and slow queries. A low hit ratio after a deploy is expected to recover within `CACHE_TTL_SECONDS`.

### Load shedding
`LoadShedding`: replicas are returning `503 overloaded` because in-flight requests reached `REPLICA_MAX_CONCURRENCY`. This protects the database. Scale API replicas (the HPA should do so); if one tenant dominates, see [Tenants](#tenants).

### Dependency unhealthy
`DependencyUnhealthy`, `StorageCircuitOpen`. `/api/v1/system/status` shows which dependency. OpenSearch down → search falls back to PostgreSQL (watch the database). Cache down → requests go to the database. S3 breaker open → uploads and processing fail fast; it half-opens automatically.

### Database pressure
`DatabasePoolSaturation`, `SlowQueries`. Look at *DB query p95 by operation*. Statement timeouts (5 s, lineage 3 s) bound each query. Options: add replicas behind PgBouncer, add a missing index, or lower a tenant's quota.

### Outbox
`OutboxRelayLagging` (oldest pending event > 2 min) → is the dispatcher up (`:9100/metrics`)? Is the broker reachable? `OutboxDeadEvents` → events that failed 10 times. Inspect `outbox_events.last_error`, fix the cause, then `python -m app.cli replay-outbox`.

### Pipelines
`PipelineDeadLetters` (a permanent failure: corrupt media, unsupported codec), `QueueBacklogGrowing`, `StaleExecutionsReaped` (workers dying mid-job: check OOM kills and disk). Dead-lettered executions can be retried from the console or with `POST /pipeline-executions/{id}/retry` after the fix.

### Tenants
`TenantHeavilyRateLimited`, `TenantSuspended`. On the tenancy dashboard, find the tenant and its enforcement state. Contact the owner, then adjust its quota (`PATCH /admin/tenants/{id}/quota`) or restore it (`POST /admin/tenants/{id}/enforcement {"action":"restore"}`). Every action is audited.
