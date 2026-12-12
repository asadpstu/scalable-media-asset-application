# API

Base path: `/api/v1`. The OpenAPI document is served at `/openapi.json`; export it with `make openapi`. Interactive docs are at `/docs` (local only). All endpoints except auth and health need `Authorization: Bearer <JWT>`, and every query is scoped to the token's tenant (another tenant's resource is a **404**, never a 403, so existence is not leaked).

## Core endpoints

| # | Method & path | Purpose |
|---|---|---|
| 1 | `POST /uploads` | Start an upload (1 KB–10 GB): returns `upload_id`, part size and the first batch of presigned part URLs. |
| 2 | `POST /uploads/{id}/complete` | Verify all parts and the stored size, then atomically register the asset (+ pipeline + outbox). **Durable before 200.** |
| 3 | `POST /assets` | Register an object that already exists in storage (idempotent). |
| 4 | `GET /assets/{id}` | Metadata by UUID (Redis + in-process cache, invalidated on write). |
| 5 | `POST /assets/search` | Filter, search and keyset-paginate assets (OpenSearch, PostgreSQL fallback). |
| 6 | `POST /transformations` | Register a transformation: inputs → outputs, with lineage closure, cycle check and reproducibility record. |
| 7 | `GET /assets/{id}/ancestors` · `/descendants` · `/lineage` | Traverse lineage in either direction (paged) or as a bounded graph. |
| 8 | `GET /assets/{id}/download` | Delivery decision: CDN URL, presigned S3 URL, or proxied stream (`/content`, with Range support). |

## Full surface (54 operations)

| Area | Operations |
|---|---|
| Health | `GET /health/live`, `GET /health/ready` (503 only when PostgreSQL is down; reports each dependency with latency) |
| Auth | `GET /auth/setup/status`, `POST /auth/setup` (first workspace only), `POST /auth/login`, `POST /auth/refresh` (rotates the refresh token; cookie or body), `POST /auth/logout`, `POST /auth/logout-all`, `POST /auth/password`, `GET /auth/sessions`, `DELETE /auth/sessions/{id}` (one of your other sessions; 404 for anyone else's), `GET /auth/me` |
| Platform admin | `GET/POST /admin/tenants`, `GET /admin/tenants/{id}`, `PATCH /admin/tenants/{id}/quota` (If-Match), `POST /admin/tenants/{id}/enforcement` (`throttle` \| `suspend` \| `restore`, with reason), `GET /admin/tenants/{id}/users`, `PATCH /admin/users/{id}` (enable or disable; disabling revokes the user's sessions; you cannot disable yourself) |
| Tenant | `GET /tenant/usage` |
| Assets | `GET /assets` (query filters, `sort`), `POST /assets`, `POST /assets/search` (metadata / complex filters), `GET /asset-statistics`, `GET/PATCH/DELETE /assets/{id}` (ETag, If-None-Match, If-Match), `GET /assets/{id}/preview`, `/download`, `/content` |
| Uploads | `POST /uploads`, `GET/DELETE /uploads/{id}`, `POST /uploads/{id}/part-urls`, `PUT /uploads/{id}/parts/{n}`, `POST /uploads/{id}/pause`, `/resume`, `/complete` |
| Lineage | `POST /transformations`, `GET /transformations/{id}`, `GET /assets/{id}/ancestors`, `/descendants`, `/lineage` |
| Pipelines | `POST/GET /pipeline-executions`, `GET /pipeline-executions/{id}`, `POST .../cancel` (202, or 200 if it finished at once), `POST .../retry` (202), `GET /pipeline-statistics`, `GET /pipeline-events`, `GET /pipeline-events/stream` (SSE) |
| System | `GET /system/status`, `GET /metrics` (Prometheus) |

## Conventions

- **Resources and methods.** Collections are plural nouns; `GET` never changes state; `PATCH` is a partial update. State changes that are not field edits are explicit actions (`/cancel`, `/retry`, `/pause`, `/resume`, `/complete`).
- **Creation** returns `201 Created` (or `202 Accepted` for queued work) with a `Location` header that resolves with `GET`.
- **Conditional requests.** Assets and tenant quotas carry an entity tag (`ETag` header and `entity_tag` field). `GET` with `If-None-Match` returns `304`; `PATCH` with `If-Match` returns `412 precondition_failed` (`stale_entity_tag`) if someone else changed the resource first, so concurrent edits are never silently lost.
- **Content integrity.** Uploads and registrations may send `checksum_sha256` (64 hex characters; anything else is `422`). The server hashes the stored bytes itself and refuses a mismatch with `409`. Without a declared checksum it records its own. Objects above 64 MiB are answered with `status: "verifying"` and an `integrity_check` pipeline run; `GET /assets/{id}/download` returns `409 asset_not_available` until that run has hashed them. `checksum_verified_at` is set only by the server.
- **Renamed paths.** `GET /assets/statistics/summary` and `GET /pipeline-summary` still answer but are deprecated (`Deprecation: true` and a `Link: rel="successor-version"` header); use `/asset-statistics` and `/pipeline-statistics`.

- **Errors** use RFC 9457 `application/problem+json` with a stable machine-readable `code`, a `retryable` flag and `request_id`:
  ```json
  {"type": "https://media-asset-server.dev/problems/upload-incomplete", "title": "Conflict", "status": 409,
   "detail": "Upload is incomplete: 0 of 1 parts recorded", "code": "upload_incomplete",
   "retryable": false, "request_id": "f56300d4..."}
  ```
  | status | codes |
  |---|---|
  | 401 / 403 / 404 | `unauthorized`, `forbidden`, `not_found` |
  | 409 | `conflict`, `upload_incomplete`, `upload_size_mismatch`, `upload_checksum_mismatch`, `checksum_mismatch`, `object_changed`, `asset_not_available`, `lineage_cycle`, `idempotency_in_progress`, … |
  | 412 | `stale_entity_tag` (If-Match did not match: read again, reapply) |
  | 413 / 416 / 422 | `payload_too_large`, `range_not_satisfiable`, `validation_failed` (with `errors[]`) |
  | 429 | `rate_limited`, `inflight_limited`, `tenant_throttled`, `tenant_suspended`, `quota_exceeded`: with `Retry-After` |
  | 503 | `overloaded` (replica concurrency limit), `dependency_unavailable`: with `Retry-After` |
- **Idempotency:** `POST /assets` and `POST /transformations` accept an `Idempotency-Key` header. Upload completion is idempotent by state (completing a completed session returns the same asset). A replay returns the original response; the same key with a different body returns 422; a concurrent duplicate returns 409 `idempotency_in_progress`. Keys expire after 24 h.
- **Pagination:** opaque `cursor` / `next_cursor` (keyset). `include_total=true` is honoured on the first page only.
- **Sorting:** `GET /assets?sort=` and `POST /assets/search` `{"sort": …}` accept `newest` (default), `oldest`, `largest`, `smallest`, `name_asc`, `name_desc`. Every order is a keyset on `(column, id)`, so pages never skip or repeat while assets are added. A cursor records its sort; replaying it under another sort is `422 invalid_cursor`. Size order is served by the index `ix_assets_tenant_size_id` (migration 0012).
- **Request IDs:** send `X-Request-ID` or one is generated; it is returned in the response and in logs and traces.
- **Backpressure:** every 429/503 carries `Retry-After`; the console's client and the k6 scripts honour it.

## Examples

### Chunked upload
```bash
TOKEN=$(curl -s localhost:8000/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"email":"admin@example.com","password":"..."}' | jq -r .access_token)

curl -s localhost:8000/api/v1/uploads -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"filename":"run-42.mp4","media_type":"video/mp4","asset_type":"raw_video",
  "size_bytes":734003200,"processing_profile":"standard","metadata":{"robot":"arm-3","site":"lab"}}'
# → 201 {"upload_id": "...", "part_size_bytes": 8388608, "total_parts": 88, "parts": [{"part_number":1,"url":"https://s3/..."}, ...]}

# PUT each part to its presigned URL (in parallel), then record the ETag:
curl -X PUT localhost:8000/api/v1/uploads/$UPLOAD/parts/1 -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"etag":"\"9b2c...\"","size_bytes":8388608}'

curl -X POST localhost:8000/api/v1/uploads/$UPLOAD/complete -H "Authorization: Bearer $TOKEN" -d '{}'
# → 200 {"asset": {"id": "...", "status": "available", ...}, "pipeline_execution": {"id": "...", "status": "queued"}}
```

### Register a transformation
```bash
curl -X POST localhost:8000/api/v1/transformations -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{
  "type": "frame_extraction", "version": "2.1.0",
  "parameters": {"fps": 1}, "code_version": "git:4be1c2a", "container_image": "media-worker:4.0.0",
  "inputs":  [{"asset_id": "<video-uuid>", "role": "source"}],
  "outputs": [{"asset_id": "<frame-uuid>", "role": "frame"}]}'
# → 201 {"id": "...", "inputs": [...], "outputs": [...]}
# A registration that would create a cycle → 409 {"code": "lineage_cycle"}
```

### Traverse lineage
```bash
curl "localhost:8000/api/v1/assets/$FRAME/ancestors?max_depth=10&limit=100" -H "Authorization: Bearer $TOKEN"
# → {"focus_asset_id": "...", "direction": "ancestors", "items": [{"asset": {...}, "depth": -1}, ...], "next_cursor": null}

curl "localhost:8000/api/v1/assets/$VIDEO/lineage?direction=both&max_depth=3&node_limit=200" -H "Authorization: Bearer $TOKEN"
# → {"nodes": [...], "edges": [{"source": "...", "target": "...", "transformation_type": "..."}], "truncated": false}
```

### Live pipeline events (SSE)
```bash
curl -N localhost:8000/api/v1/pipeline-events/stream -H "Authorization: Bearer $TOKEN" -H 'Last-Event-ID: 1234'
# id: 1235
# event: stage.progress
# data: {"execution_id": "...", "stage": "frame_extraction", "progress": 40}
```
Streams resume from `Last-Event-ID`, send keep-alives every 15 s, and close after 15 minutes (the client reconnects).
