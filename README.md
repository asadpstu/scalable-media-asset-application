# Scalable Media Asset Server

A complete Dockerized reference implementation for Scalable Media Asset Server. It manages media uploading pipeline by UUID, stores object bytes in S3-compatible storage, keeps durable metadata and transformation lineage in PostgreSQL, searches with OpenSearch, caches and rate-limits with Redis, processes real derivatives with FFmpeg/FFprobe/Pillow, and streams durable job progress to a React console through SSE.

## Start with one command

Prerequisites: Docker Desktop with at least 8 GB RAM and ports `3000`, `3001`, `5601`, `8000`, `9000`, `9001`, `9090`, `9093`, and `9200` available.

```bash
docker compose up --build

or

make up
```

## In case of application startup problem -
```bash
docker compose down --volumes --remove-orphans
docker stop $(docker ps -aq) 2>/dev/null || true
docker rm -f $(docker ps -aq) 2>/dev/null || true
docker volume rm $(docker volume ls -q) 2>/dev/null || true
docker image rm -f $(docker image ls -aq) 2>/dev/null || true
docker network prune -f
docker builder prune -a -f
docker system prune -a --volumes -f
```

The command builds the backend and frontend, starts PostgreSQL, Redis, MinIO, OpenSearch, three API replicas behind Nginx, two queue-isolated worker classes, Prometheus, Alertmanager, and Grafana, creates the object bucket, validates startup contracts, runs Alembic, and creates the search index.

No tenant, user, media asset, or pipeline is seeded. On the first visit, create the initial workspace and platform administrator.

## Service URLs

| Surface | URL | Access |
|---|---|---|
| Scalable Media Asset Server | http://localhost:3000 | First-run setup, then your own account |
| Swagger UI | http://localhost:8000/docs | Bearer token from `/api/v1/auth/login` |
| MinIO Console | http://localhost:9001 | `minioadmin` / `minioadmin` locally |
| OpenSearch Dashboards | http://localhost:5601 | Local development only |
| Prometheus | http://localhost:9090 | Local development only |
| Alertmanager | http://localhost:9093 | Local development only |
| Grafana | http://localhost:3001 | `admin` / `admin` locally |

## First-run setup and multiple teams

1. Open `http://localhost:3000`.
2. Create the first workspace and administrator. This account receives the `platform_admin` role.
3. Open **Administration** to create additional isolated team workspaces, their administrator accounts, and explicit request/storage/upload/pipeline budgets.
4. Each tenant is isolated through JWT tenant claims, SQL predicates, OpenSearch tenant filters, object-key prefixes, SSE filtering, quotas, and shared Redis counters.


## Useful commands

```bash
# Services, including successful one-shot initialization containers
docker compose ps -a

# Follow application logs
docker compose logs -f api-gateway backend-1 worker-media worker-large frontend

# Backend contract and media tests
docker compose run --rm backend-1 pytest -q

# Load test; use the account created during first-run setup
SMAS_ADMIN_EMAIL='you@example.com' SMAS_ADMIN_PASSWORD='your-password' make load-test

# Destructive reset of this Compose project only
make reset
```


