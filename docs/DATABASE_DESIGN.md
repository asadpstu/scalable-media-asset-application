# Database Design

PostgreSQL 16 is the system of record. 19 tables are managed by Alembic migrations `0001`–`0005`. Migrations use expand/contract, so a rolling deploy can run old and new code against one schema. CI runs `upgrade → downgrade 0003 → upgrade → alembic check` to prove that downgrades work and that the models match the migrations.

## Core tables

The four tables the lineage feature stands on, plus tenancy:

```mermaid
erDiagram
    tenants ||--o{ assets : owns
    tenants ||--|| tenant_quotas : "limits"
    tenants ||--|| tenant_enforcement : "state"
    assets ||--o{ transformation_inputs : "consumed by"
    assets ||--o| transformation_outputs : "produced by (at most one)"
    transformations ||--|{ transformation_inputs : has
    transformations ||--|{ transformation_outputs : has
    assets ||--o{ lineage_closure : "ancestor / descendant"
    pipeline_executions ||--o{ transformations : "ran"
```

### `assets`
| column | type | notes |
|---|---|---|
| `id` | `varchar(36)` PK | UUID, the public identifier |
| `tenant_id` | FK → tenants | every query is tenant-scoped |
| `asset_type`, `media_type`, `filename` | text | |
| `bucket`, `object_key`, `object_version` | text | S3 reference; `UNIQUE(tenant_id, bucket, object_key, object_version)` |
| `size_bytes`, `checksum_sha256`, `etag` | | size is verified against S3 on upload completion |
| `status` | `uploading \| available \| failed \| deleted` | soft delete keeps lineage intact |
| `metadata` | `jsonb` | GIN index for containment filters (`@>`) |
| `preview_asset_id` | FK → assets | |
| `created_at`, `updated_at`, `deleted_at` | timestamptz | |

Indexes: `(tenant_id, created_at, id)` is the keyset pagination path for 100K+ asset browsing. Also `(tenant_id, asset_type, created_at)`, `(tenant_id, status, created_at)`, `(tenant_id, filename)` and `GIN(metadata)`.

### `transformations`, `transformation_inputs`, `transformation_outputs`
A transformation is a reproducibility record: type, version, parameters, code version, container image, and the pipeline execution that ran it. Inputs and outputs are many-to-many link tables with a role and an ordinal. `UNIQUE(transformation_outputs.asset_id)` enforces that **an asset is produced by at most one transformation**, so its provenance is never ambiguous. Foreign keys to assets use `ON DELETE RESTRICT`, so history cannot be deleted from under lineage.

### `lineage_closure` (the traversal index)
| column | notes |
|---|---|
| `ancestor_id`, `descendant_id` | PK `(ancestor_id, descendant_id)` |
| `tenant_id` | redundant, for tenant-scoped scans and defence in depth |
| `min_depth` | shortest path length (≥ 1) |

Indexes: `(ancestor_id, min_depth, descendant_id)` for descendants and `(descendant_id, min_depth, ancestor_id)` for ancestors. Each direction is one index range scan, already ordered for keyset pagination by `(distance, id)`.

### Tenancy and operations
`tenants`, `users`, `tenant_quotas` (rps, burst, in-flight, concurrent jobs, storage, upload size), `tenant_usage`, `tenant_enforcement` (`normal | throttled | suspended`, reason, until, actor), `upload_sessions` / `upload_parts`, `pipeline_executions` (heartbeat, attempts, `error_class`), `processing_jobs`, `job_events` (bigint id: the SSE `Last-Event-ID` cursor), `workload_processes` (tenant → host → process group, for scoped termination), `outbox_events`, `idempotency_records`, `audit_events`.

## Lineage write path (atomic, cycle-safe)

`services.lineage.register_transformation` runs in **one transaction**:

1. `pg_advisory_xact_lock(hash(tenant))` serializes lineage writes **per tenant**, so two concurrent `A→B` / `B→A` registrations cannot both pass the cycle check. Tenants never wait on each other.
2. Cycle check: reject if any output is already an ancestor of (or equal to) any input. This is a single closure lookup.
3. Insert the transformation, inputs and outputs.
4. Insert closure rows for every (ancestor-of-input ∪ input) × (output ∪ descendant-of-output) pair, keeping the minimum depth:

```sql
WITH parents(id) AS (SELECT unnest(:inputs)), children(id) AS (SELECT unnest(:outputs)),
ups AS (SELECT id AS a, 0 AS d FROM parents
        UNION ALL SELECT c.ancestor_id, c.min_depth FROM lineage_closure c JOIN parents p ON c.descendant_id = p.id),
downs AS (SELECT id AS x, 0 AS d FROM children
          UNION ALL SELECT c.descendant_id, c.min_depth FROM lineage_closure c JOIN children ch ON c.ancestor_id = ch.id)
INSERT INTO lineage_closure (ancestor_id, descendant_id, tenant_id, min_depth)
SELECT a, x, :tenant, min(ups.d + downs.d + 1) FROM ups CROSS JOIN downs GROUP BY a, x
ON CONFLICT (ancestor_id, descendant_id) DO UPDATE SET min_depth = LEAST(lineage_closure.min_depth, EXCLUDED.min_depth);
```

5. Write the outbox event. Commit.

## Lineage queries (both directions)

Both directions rest on the **ancestor-descendant duality**: each `lineage_closure` row records one (ancestor, descendant) pair, so the descendants of X and the ancestors of X are the same rows read by opposite columns. Two indexes, one leading with `ancestor_id` and one with `descendant_id`, make each direction a single range scan.

**Descendants of an asset**, one page, nearest first:

```sql
SELECT a.*, c.min_depth
FROM lineage_closure c
JOIN assets a ON a.id = c.descendant_id
WHERE c.ancestor_id = :asset_id AND c.tenant_id = :tenant
  AND c.min_depth <= :max_depth AND a.status <> 'deleted'
  AND (c.min_depth, c.descendant_id) > (:cursor_depth, :cursor_id)   -- keyset cursor
ORDER BY c.min_depth, c.descendant_id
LIMIT :limit + 1;
```

**Ancestors** is the same query with `descendant_id = :asset_id` and the join on `ancestor_id`. The API returns ancestors with negative depth and descendants with positive depth, so a client can lay out the graph directly. `GET /assets/{id}/lineage?direction=both` builds a bounded subgraph (node budget, `truncated` flag) and adds the edges between the returned nodes from the link tables.

Lineage reads run with a 3 s `statement_timeout`, and results are cached per tenant **lineage generation**: any lineage write bumps the generation, so stale graphs are never served.

## Closure table vs recursive CTE: measured

Results from `backend/tests/perf/bench_lineage.py` (PostgreSQL 16 in Docker on a developer laptop; 15 runs each; raw output in [`evidence/lineage-benchmark.md`](evidence/lineage-benchmark.md)):

| graph | query | recursive CTE p50 | closure p50 | rows |
|---|---|---|---|---|
| chain of 500 | all descendants | 9.55 ms | 0.30 ms | 500 |
| chain of 500 | all ancestors | 9.49 ms | 0.21 ms | 500 |
| 1 video → 20,000 frames → 20,000 thumbnails | all descendants | 57.80 ms | 1.92 ms | 40,000 |
| 200 stacked diamonds | all ancestors | 12.15 ms | 0.22 ms | 600 |
| any | first page of 100 by depth | n/a | 0.14–0.16 ms | 100 |

**Decision:** use the closure table for reads; reads are 30–50× faster, and the cost of a page is independent of graph size. The trade-offs we accept:
- **Storage is O(n²) for long chains** (a 500-deep chain produces 125K rows). Real media lineage is wide and shallow (video → frames → thumbnails, depth ≤ 3–4), where the closure size is about 2–3× the edge count.
- **Writes do more work** (one insert per new reachable pair), serialized per tenant. Worker frame batches register up to 250 outputs per transaction to amortize this.
- **The edge tables stay the source of truth.** `python -m app.cli rebuild-closure` recomputes the closure from edges with the recursive CTE, and `verify-closure` checks closure = transitive closure of edges. Both are covered by a random-DAG property test.

## Other design choices

- **Keyset pagination everywhere** (`(created_at, id)` for assets, `(min_depth, id)` for lineage, `id` for events). There is no `OFFSET`; exact totals are opt-in (`include_total`) and only computed for the first page.
- **Durable registration:** the asset row, transformation, closure and outbox commit together before 2xx. OpenSearch is a projection that the dispatcher rebuilds from the outbox and that `bootstrap` can fully re-index.
- **Idempotency:** `idempotency_records(tenant, operation, key)` is unique, with a request fingerprint. A replay returns the stored response; reusing a key with a different body returns 422.
- **Timeouts:** 5 s default `statement_timeout`, 3 s for lineage, and a 3 s pool timeout, so a saturated database sheds load instead of queueing indefinitely.
