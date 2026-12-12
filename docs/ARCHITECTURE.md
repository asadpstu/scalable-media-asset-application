# Architecture

## Summary

The system is a **modular monolith**: one backend codebase deployed as several independently scaled process types. PostgreSQL is the source of truth for asset metadata, lineage, tenancy and job state. Object bytes live in S3-compatible storage (MinIO locally) and never pass through the API on the hot path. All side effects outside PostgreSQL (search projection, job dispatch) go through a **transactional outbox**, so a successful response always means the registration is durable.

```mermaid
flowchart LR
    subgraph Clients
        UI[React console]
        SDK[API clients / pipelines]
    end

    UI -->|static| FE[nginx: console]
    UI -->|/api| FE
    FE --> GW
    SDK --> GW[nginx gateway<br/>least_conn, re-resolving upstreams]

    subgraph API["API tier (stateless, N replicas)"]
        A1[FastAPI replica]
        A2[FastAPI replica]
        A3[FastAPI replica]
    end
    GW --> A1 & A2 & A3

    subgraph Data
        PG[(PostgreSQL<br/>assets, lineage closure,<br/>tenancy, outbox)]
        RC[(Redis cache<br/>allkeys-lru: principals,<br/>assets, rate buckets)]
        RB[(Redis broker<br/>noeviction + AOF)]
        OS[(OpenSearch<br/>search projection)]
        S3[(S3 / MinIO<br/>object bytes)]
    end

    A1 & A2 & A3 --> PG
    A1 & A2 & A3 --> RC
    A1 & A2 & A3 -. search .-> OS
    A1 & A2 & A3 -. presign only .-> S3
    SDK -->|presigned multipart PUT / GET| S3

    subgraph Background
        D[Outbox dispatcher<br/>FOR UPDATE SKIP LOCKED]
        M[Maintenance loop<br/>reaper, expiry, gauges,<br/>tenant enforcement]
        W1[Celery workers: media]
        W2[Celery workers: media-large]
    end
    PG --> D
    D --> RB --> W1 & W2
    D --> OS
    W1 & W2 --> S3
    W1 & W2 --> PG
    M --> PG
    M -->|SIGTERM / SIGKILL process group| W1 & W2

    subgraph Observability
        P[Prometheus + alert rules] --> AM[Alertmanager]
        G[Grafana dashboards]
    end
    A1 & A2 & A3 & D & M & W1 & W2 -. /metrics .-> P
    P --> G
```

## Process types

| Process | Scales by | Responsibility |
|---|---|---|
| `backend-N` (FastAPI, uvicorn) | CPU / request rate (HPA) | Auth, validation, metadata reads/writes, lineage queries, presigned URL issue, SSE streams. Stateless. |
| `api-gateway` (nginx) | Connections | Load-balancing (`least_conn`), keep-alive pooling, coarse per-IP flood guard, retries **only** on connection failure. |
| `pipeline-dispatcher` | Outbox depth | Claims outbox rows with `SKIP LOCKED`, publishes Celery tasks and OpenSearch upserts, retries with backoff, dead-letters poison events. |
| `maintenance` | Singleton (safe to run more: every job takes its own advisory lock) | Reaps stale executions (missed heartbeats); **re-dispatches stalled executions** (`queued`/`retrying` with no progress for `STALLED_EXECUTION_SECONDS`, only while their broker queue is empty); expires upload sessions and aborts their multipart uploads; purges idempotency keys and ended auth sessions; re-publishes session revocations to Redis; publishes gauges; applies tenant enforcement. |
| `worker-media` / `worker-large` | Queue depth | FFmpeg/Pillow processing in isolated process groups. Large sources (> 2 GiB) go to a separate queue so one 10 GB file cannot block small jobs. A task that cannot reach PostgreSQL is **retried, never acknowledged**, so a database outage cannot lose a job. |

## Backend modules (`backend/app`)

```
api/          HTTP only: routers per domain, dependencies (auth, principal, rate/in-flight gates), error handlers, middleware
core/         settings, logging, request context, metrics, security, tracing, error taxonomy
db/           engine/session, declarative base, portable column types
models/       SQLAlchemy tables, one module per domain
schemas/      Pydantic request/response contracts, one module per domain
services/     transactions and business rules (assets, uploads, lineage, pipelines, tenancy, idempotency, outbox)
infra/        adapters: object storage (+ circuit breaker), cache, rate limiter, search
processing/   media pipeline split by concern: toolchain, renditions, frames, persistence, workload (process groups)
workers/      Celery app, tasks, dispatcher, maintenance loop
cli/          preflight, bootstrap, export-openapi, rebuild/verify closure, reconcile usage, replay outbox
```

Dependency rule: `api → services → (models, infra)`; `workers/processing → services`. Routers contain no SQL; services contain no HTTP types. Every derived asset (API or worker) is registered through the same `services.lineage.register_transformation` code path.

## Frontend modules (`frontend/src`)

Feature-sliced layout, one dependency direction, enforced by ESLint (`no-restricted-imports` per layer):

| Layer | Holds | May import |
|---|---|---|
| `app/` | shell, navigation, command palette, activity centre, sign-in, theme | everything below |
| `features/<page>/` | one page and its private logic (overview, assets, uploads, lineage, pipelines, architecture, account, admin); each page is its own lazily loaded chunk | `entities/`, `shared/` |
| `entities/<domain>/` | domain types, typed API clients, reusable domain UI (`AssetPreview`, `AssetPicker`, `ProcessingOptions`), the live pipeline-event stream, session API and actions | other entities, `shared/` |
| `shared/` | HTTP client, SSE parser, hash router, formatting, design-system components | nothing domain-specific |

Features never import each other: anything two pages need moves down to `entities/`. Pages render inside an error boundary, so one failing view cannot blank the console. See the [repository layout](../README.md#repository-layout).

## Key flows

### Upload (1 KB – 10 GB)
1. `POST /uploads` registers a session and returns presigned part URLs (part size adapts: 8–64 MiB, ≤ 10,000 parts).
2. The client PUTs parts **directly to S3** in parallel (bytes never touch the API), recording each part's ETag via `PUT /uploads/{id}/parts/{n}`. Sessions survive reloads (`pause`/`resume`, missing-part detection).
3. `POST /uploads/{id}/complete` completes the multipart upload, **verifies the stored size against the declared size**, and in one PostgreSQL transaction creates the asset, the optional pipeline execution and the outbox events. Only then does it return 200: durability before success.

### Sign-in and sessions
`POST /auth/login` creates an `auth_sessions` row and returns a 15-minute access token (JWT naming the session) plus a refresh token. Browsers get the refresh token only as an `HttpOnly; Secure; SameSite=Strict` cookie. `POST /auth/refresh` rotates it, and replaying an old one revokes the session (theft detection). Revocations (`/logout`, `DELETE /auth/sessions/{id}`, `/logout-all`, password change, user disabled) are written to PostgreSQL and published to Redis; every request re-checks its session. Details: [SECURITY.md](SECURITY.md#authentication-and-authorization).

### Processing
Dispatcher → Celery queue (`media` or `media-large`) → worker runs FFmpeg in its own process group, heartbeats, uploads derivatives, registers them (assets + transformation + closure rows) in one transaction, and emits job events that stream to the console over SSE. Three independent safety nets keep a job from being lost or run twice:

- the outbox re-sends anything committed but not yet published;
- the reaper re-queues work whose heartbeat stopped, and the stalled sweep re-dispatches work whose message vanished;
- a per-execution advisory lock makes a duplicate delivery a no-op.

The chaos runs measure all three ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md)).

### Lineage
Writes take a per-tenant advisory lock, reject cycles through the closure table, and insert edges plus closure rows atomically. Reads rely on the **ancestor-descendant duality**: every closure row is one (ancestor, descendant) pair, so "what was this made from" and "what was made from this" are the same table read from opposite ends, each a single index range scan. See [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

### Noisy neighbour
Each tenant has a token bucket (rps/burst) and an in-flight cap enforced in Redis. Sustained violations escalate `normal → throttled → suspended`; suspension **terminates the tenant's running work** by signalling only that tenant's FFmpeg process groups (`SIGTERM`, then `SIGKILL` after a grace period) while other tenants' jobs on the same worker continue. See [SCALABILITY.md](SCALABILITY.md#noisy-neighbour-isolation).

## Why a modular monolith, not microservices

Assets, lineage and job state must change in one transaction (a derived asset without its lineage edge is corruption). Splitting them across services would need sagas for every registration with no scaling benefit, because each process type already scales independently. The module boundaries above are the seams along which a service could be extracted later (search projection and processing are already asynchronous consumers).
