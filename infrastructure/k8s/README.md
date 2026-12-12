# Production deployment overlay

These manifests provide the application-level pieces for the 99.9% target: at least three API replicas, zero-unavailable rolling updates, a disruption budget, autoscaling, queue-isolated media workers, health probes, and an ingress contract.

Create `media-server-secrets` externally with `DATABASE_URL` (direct PostgreSQL, used by workers, the dispatcher, maintenance and PgBouncer), `POOLED_DATABASE_URL` (the same credentials with host `media-pgbouncer:5432`, used by the API), `REDIS_URL`, `OPENSEARCH_URL`, `S3_*`, `JWT_SECRET`, and `CDN_BASE_URL`. Production databases, Redis, OpenSearch, S3, CDN/WAF, certificates, and secret management should be managed multi-AZ services rather than pods from this repository.

The image name in the base (`REGISTRY_NOT_CONFIGURED/scalable-media-asset-server`) is deliberately unusable: deployments go through `scripts/deploy-verified.sh`, which verifies the image's signature and attestations and renders an environment overlay (`infrastructure/environments/{development,production}`) with the image pinned to the CI-built `sha256` digest. Applying the base directly is refused by that gate rather than silently deploying a tag. Roll back by redeploying the previous digest, or with `kubectl rollout undo deployment/media-api -n scalable-media`. See `docs/DEPLOYMENT.md`.

Two dispatcher replicas recover committed Celery jobs and OpenSearch projection events from the transactional outbox. Duplicate delivery is safe because job consumers use PostgreSQL advisory execution locks and search writes are idempotent.
