# Deployment

## Local (Docker Compose)

Prerequisites: Docker Desktop with ≥ 8 GB RAM; ports 3000, 3001, 5432, 8000, 9000, 9001, 9090, 9093 and 9200 free.

```bash
make env     # once: creates .env from .env.example (edit secrets for anything shared)
make up      # build and start everything; waits until every service is healthy
```

| URL | Service |
|---|---|
| http://localhost:3000 | Web console (first visit: create the workspace and admin) |
| http://localhost:8000/docs | API (OpenAPI UI) through the gateway |
| http://localhost:3001 | Grafana (`GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`, default admin/admin locally) |
| http://localhost:9090 | Prometheus · http://localhost:9093 Alertmanager |
| http://localhost:9001 | MinIO console |

Startup order is enforced by health checks. `app-init` runs `preflight` (settings, OpenAPI contract, FFmpeg/Pillow toolchain), then `alembic upgrade head`, then `bootstrap` (bucket + search index + keyset re-index), and exits; APIs and workers start only after it succeeds. OpenSearch Dashboards is optional: `docker compose --profile tools up -d`.

### Process topology

| Service | Replicas | Notes |
|---|---|---|
| `api-gateway` | 1 | nginx, re-resolves replicas via Docker DNS |
| `backend-1..3` | 3 | one shared image `scalable-media-asset-server/backend:${IMAGE_TAG}` |
| `pipeline-dispatcher`, `maintenance` | 1 each | health-checked on `:9100/metrics` |
| `worker-media`, `worker-large` | 1 each | Celery, prefetch 1, 60 s stop grace period |
| `redis-cache` / `redis-broker` | 1 each | LRU cache vs. no-eviction AOF broker |
| `postgres`, `minio`, `opensearch` | 1 each | data tier (managed services in production) |
| `prometheus`, `alertmanager`, `grafana` | 1 each | observability |

### Zero-downtime API rebuild

`docker compose up --build` recreates all replicas at once (a few seconds of 502s). Use the rolling target instead:

```bash
make rolling   # build once, then replace backend-1, -2, -3 one at a time, waiting for health
```

Verified: 789 of 789 continuous `POST /assets/search` requests succeeded while all three replicas were replaced.

### Common operations

```bash
make logs                                            # follow all logs
docker compose exec backend-1 python -m app.cli verify-closure      # lineage closure = edges?
docker compose exec backend-1 python -m app.cli rebuild-closure     # recompute from edges
docker compose exec backend-1 python -m app.cli reconcile-usage     # fix tenant storage counters
docker compose exec backend-1 python -m app.cli replay-outbox       # retry dead outbox events
docker compose run --rm app-init python -m app.cli bootstrap        # re-create bucket/index, re-index
make down      # stop (keeps data)
make reset     # destroy volumes and rebuild from scratch
```

## Kubernetes (`infrastructure/k8s`)

Kustomize base: namespace, ConfigMap, API Deployment + Service + HPA + PDB, dispatcher, maintenance, two worker Deployments with HPAs and a PDB, a migration Job, and an Ingress.

```bash
kubectl create namespace scalable-media
kubectl create secret generic media-server-secrets -n scalable-media \
  --from-literal=JWT_SECRET=... --from-literal=DATABASE_URL=... --from-literal=REDIS_URL=... \
  --from-literal=BROKER_URL=... --from-literal=OPENSEARCH_URL=... \
  --from-literal=S3_ACCESS_KEY=... --from-literal=S3_SECRET_KEY=...
kubectl apply -k infrastructure/k8s
```

- **Rollout:** API `maxUnavailable: 0, maxSurge: 1`, readiness on `/health/ready`, a `preStop` sleep so the load balancer drains before SIGTERM, and a 30 s termination grace.
- **Migrations:** the `media-migrate` Job runs `preflight` + `alembic upgrade head` before the new Deployment rolls. Migrations are expand/contract: a release only adds (nullable or defaulted) columns and tables, and the release after it removes what is unused. Old and new pods can therefore share a schema during a rollout, and a rollback needs no downgrade.
- **Workers:** the worker HPA scales on CPU; per-queue Deployments keep `media-large` from starving `media`. The termination grace allows in-flight FFmpeg to finish or be checkpointed, and the reaper requeues anything left stale.
- **Managed services expected in production:** PostgreSQL with HA (RDS/Cloud SQL) plus PgBouncer, ElastiCache-style Redis (separate cache and broker), S3, OpenSearch Service, and a CDN in front of `CDN_BASE_URL`.

## Configuration

All settings are environment variables (see `.env.example` and `backend/app/core/config.py`). The ones that matter most in production:

| Variable | Default | Purpose |
|---|---|---|
| `ENVIRONMENT` | `local` | `staging`/`production` refuse to start with development secrets |
| `JWT_SECRET`, `JWT_ISSUER`, `JWT_AUDIENCE` | dev values | token signing and validation |
| `DATABASE_URL`, `DB_POOL_SIZE`, `DB_STATEMENT_TIMEOUT_MS` | | pool sized below PgBouncer/DB limits |
| `DB_TRANSACTION_POOLER` | `false` | `true` for the API when `DATABASE_URL` points at PgBouncer (Compose and k8s set it). Workers must stay direct. |
| `POOLED_DATABASE_URL` (k8s secret) | | API connection string via `media-pgbouncer:5432` |
| `RATE_LIMIT_FALLBACK_PROCESSES` | `60` | max API processes; each takes this share of a tenant budget while Redis is down |
| `CHECKSUM_INLINE_MAX_BYTES` | `67108864` | objects up to this size are hashed during the request; larger ones stay `verifying` until a worker hashes them |
| `SEARCH_CACHE_TTL_SECONDS` | `2` | identical searches share a result this long (equal to the index refresh interval; `0` disables) |
| `RESTRICTED_DOWNLOAD_TTL_SECONDS` | `60` | lifetime of audited links for `restricted` assets |
| `REDIS_URL`, `BROKER_URL` | cache / broker | keep them on separate instances |
| `ACCESS_LOG_SAMPLE_RATE` | 1.0 (0.1 in Compose and k8s) | share of successful requests faster than `SLOW_REQUEST_MS` that get an access-log line; failures and slow requests are always logged, and Prometheus counts all |
| `SLOW_REQUEST_MS` | 500 | requests at least this slow are always logged |
| `LOG_ASYNC` | true | log lines are written by a background thread from a bounded queue, so a slow stdout never blocks a request |
| `REPLICA_MAX_CONCURRENCY` | 64 | per-process in-flight cap before `503 overloaded` |
| `WEB_CONCURRENCY` | 2 (`serve-api.sh`), 3 (Compose), 1 (k8s) | uvicorn processes per API container; each has its own DB pool and in-flight cap. Compose sets it from `API_PROCESSES_PER_REPLICA` |
| `DEFAULT_REQUESTS_PER_SECOND`, `DEFAULT_BURST`, `DEFAULT_MAX_INFLIGHT_REQUESTS` | 500 / 1000 / 200 | default tenant quota |
| `CDN_BASE_URL` | unset | enables CDN delivery for immutable derivatives |
| `OPENSEARCH_INDEX` | `media-assets-v4` | bump on mapping changes, then run `bootstrap` |
| `OTEL_ENABLED`, `OTEL_EXPORTER_OTLP_ENDPOINT` | off | tracing |

**Changing `OPENSEARCH_INDEX` (or any shared setting) requires recreating every backend process**, not only the API: a dispatcher still on the old value keeps projecting into the old index. `docker compose up -d` (or a Kubernetes rollout of all Deployments) does this.
