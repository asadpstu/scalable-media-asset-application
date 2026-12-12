# Scalable Media Asset Server

A media asset server for large-scale research data. It stores objects (1 KB–10 GB) in S3-compatible storage referenced by UUID, keeps durable metadata and **bidirectional transformation lineage** in PostgreSQL, processes media into derivatives with FFmpeg/Pillow, isolates tenants (including forced termination of a noisy tenant's running work), and ships a React console with an asset browser, a lineage graph, a resumable chunked upload wizard and a live pipeline dashboard.

| | |
|---|---|
| **Design (start here)** | [docs/DESIGN.md](docs/DESIGN.md): the 3-page summary with the architecture diagram, key endpoints, core tables, a lineage query and console screens |
| Architecture | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): modular monolith, outbox, process topology (Mermaid diagram) |
| Data model and lineage | [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md): tables, closure table, lineage queries, benchmark |
| API | [docs/API.md](docs/API.md): core endpoints, errors, idempotency, examples (live OpenAPI at `/docs`) |
| Scale and availability | [docs/SCALABILITY.md](docs/SCALABILITY.md): **what is measured vs. what is a target** |
| Operations | [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) · [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (release pipeline) · [docs/DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md) (measured RTO/RPO) · [docs/SECURITY.md](docs/SECURITY.md) |
| Console | [docs/FRONTEND.md](docs/FRONTEND.md): design system, pages, accessibility |
| Quality | [docs/TESTING.md](docs/TESTING.md) · [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md) · [docs/FINAL_IMPLEMENTATION_REPORT.md](docs/FINAL_IMPLEMENTATION_REPORT.md) · [evidence](docs/evidence/README.md) |

## Quick start

Prerequisites: Docker Desktop with at least 8 GB RAM; ports `3000`, `3001`, `5432`, `8000`, `9000`, `9001`, `9090`, `9093`, `9200` free.

```bash
make env   # once: create .env from .env.example
make up    # build and start everything (waits until healthy)
```

Open http://localhost:3000 and create the first workspace and administrator (it becomes `platform_admin`). Nothing is seeded.

| Surface | URL | Access |
|---|---|---|
| Web console | http://localhost:3000 | your account |
| API docs (Swagger) | http://localhost:8000/docs | Bearer token from `POST /api/v1/auth/login` |
| Grafana | http://localhost:3001 | `admin` / `admin` locally |
| Prometheus / Alertmanager | http://localhost:9090 / http://localhost:9093 | local only |
| MinIO console | http://localhost:9001 | `minioadmin` / `minioadmin` locally |

## Repository layout

```
backend/
  app/
    api/          routers per domain, dependencies (auth, rate/in-flight gates), errors, middleware
    core/         settings, logging, metrics, tracing, security, error taxonomy
    db/ models/ schemas/   persistence and API contracts, one module per domain
    services/     business rules and transactions (assets, uploads, lineage, pipelines, tenancy)
    infra/        storage (+ circuit breaker), cache, rate limiter, search
    processing/   media pipeline: toolchain, renditions, frames, persistence, process groups
    workers/      Celery app and tasks, outbox dispatcher, maintenance loop
    cli/          preflight, bootstrap, closure rebuild/verify, usage reconcile, outbox replay, integrity, supply chain
  alembic/        migrations 0001–0012 (expand/contract)
  tests/          unit/ · integration/ (real PostgreSQL, Redis, MinIO, FFmpeg) · perf/
frontend/src/
  app/            shell, navigation, command palette (⌘K), activity centre, session, theme
  features/       one folder per page: overview · assets · uploads · lineage · pipelines · architecture · account · admin
  entities/       per domain: types, typed API client, reusable domain UI, live event stream
  shared/         API client, SSE parser, hash router, formatting, design-system components
  styles/         design tokens (light/dark), base, components, layout, pages
infrastructure/   nginx gateway, Prometheus rules, Grafana dashboards (generated), Kubernetes manifests
tests/load/       k6: smoke, ramp/spike/noisy-neighbour, closed-loop capacity, open-model ladder
tests/chaos/      fault injection (PostgreSQL, PgBouncer, Redis) under live traffic
e2e/              Playwright end-to-end suite with axe accessibility scans (runs in Docker)
scripts/          verified deploy, backup + restore drill, release packaging
docs/             design documents and measured evidence
```

## Develop and test

```bash
make test             # backend unit + integration tests (184) against real services
make lint typecheck   # ruff + ESLint + tsc, mypy
make frontend-check   # frontend tests (71) + production build
make e2e              # Playwright end-to-end + accessibility against the running stack
make audit            # pip-audit + npm audit
make rolling          # rebuild API replicas one at a time (no downtime)
make logs             # follow logs
make reset            # destroy this project's volumes and rebuild
```

Load tests run against the live stack with the account you created:

```bash
SMAS_ADMIN_EMAIL='you@example.com' SMAS_ADMIN_PASSWORD='your-password' make load-smoke
SMAS_ADMIN_EMAIL='you@example.com' SMAS_ADMIN_PASSWORD='your-password' BASELINE_RPS=300 SPIKE_RPS=800 make load-test
make load-ladder                       # 300 → 1K → 2.5K → 5K → 10K req/s, per-step SLO verdicts
python3 tests/chaos/chaos.py           # dependency faults under traffic (about 10 minutes)
scripts/db-backup.sh                   # database dump + restore drill
```

## Multiple teams

The platform admin creates isolated workspaces in **Administration**, each with its own administrator and quotas (requests/s, burst, concurrent requests, concurrent jobs, storage, upload size). Isolation is enforced by JWT tenant claims, tenant-scoped SQL (including the lineage closure), tenant object-key prefixes, OpenSearch filters, SSE filtering and Redis counters. A tenant that keeps exceeding its quota is throttled, then suspended, and its running processing is terminated without affecting other tenants.

## Troubleshooting

- **A service stays unhealthy:** `docker compose ps -a` and `docker compose logs <service>`; `app-init` must exit 0 (it validates config, runs migrations and creates the bucket and index).
- **Search returns nothing new after changing `OPENSEARCH_INDEX`:** recreate *all* backend services (`docker compose up -d`), then `docker compose run --rm app-init python -m app.cli bootstrap`.
- **Start from scratch** (this project only): `make reset`.
