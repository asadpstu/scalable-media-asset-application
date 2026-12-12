# Security

## Authentication and authorization
- **Passwords:** bcrypt with a per-user salt; inputs capped at 72 bytes (bcrypt's limit, enforced by the schema). Unknown users are checked against a dummy hash so response timing does not reveal which emails exist.
- **Login throttling:** fixed windows in Redis, 10 attempts per 5 minutes **per IP and per email** independently.
- **Client address cannot be spoofed:** uvicorn honours `X-Forwarded-For` only from the two proxy hops (`FORWARDED_ALLOW_IPS`: the console nginx and the API gateway at fixed addresses), never `*`. A client-written `X-Forwarded-For` therefore cannot pick a fresh IP to slip past the per-IP login limit (verified: requests with rotating forged addresses were still throttled by real address).
- **Tokens:** JWT (PyJWT) with HS256 by default; `iss`, `aud`, `exp` and `iat` are validated, and lifetime is 60 minutes. The principal (user active, tenant state) is re-checked on every request through a 30 s cache, so a disabled user loses access within 30 s.
- **Roles:** `platform_admin` (tenant management, quotas, enforcement), tenant `admin`, `researcher`. Admin routes are enforced server-side; the console only hides them.
- **First-run setup:** `POST /auth/setup` works only while no tenant exists.

## Tenant isolation
- Every query filters by the principal's `tenant_id`. The lineage closure carries `tenant_id` too, so a traversal cannot leave the tenant even if an edge were wrong.
- A cross-tenant ID returns **404**, never 403, so resource existence does not leak. Integration tests cover this (`test_uploads_and_tenancy.py`).
- Object keys are prefixed by tenant; presigned URLs are issued only after the ownership check and expire (upload 1 h, download 15 min).
- Cache keys and lineage cache generations are tenant-namespaced.

## Input and transport
- Pydantic validates every body; lists are bounded (e.g. ≤ 1,000 inputs and ≤ 10,000 outputs per transformation; page sizes capped); metadata keys used in search are validated against a pattern before reaching queries.
- **Content integrity:** a client-supplied SHA-256 is treated as a claim. The server hashes the stored bytes itself, for multipart uploads and for registration, before an asset becomes `available`. A mismatch is refused (`409 upload_checksum_mismatch` / `checksum_mismatch`), and a rejected upload's object is deleted and its storage reservation released. Objects above `CHECKSUM_INLINE_MAX_BYTES` (64 MiB) stay `verifying` and cannot be downloaded until a worker has streamed and hashed them. `checksum_verified_at` records when the server checked the bytes. The `x-amz-meta-sha256` object metadata is client-set, so it is never read back as evidence.
- **Object identity:** every read (download, preview, proxied content, processing, presigned and CDN URLs) is pinned to the catalogued `object_version` when the bucket is versioned. Keys are also never rewritten: each upload and each derived output gets a new key.
- Upload completion also verifies the stored size against the declared size and the tenant's limit.
- Media processing runs FFmpeg/FFprobe as subprocesses with argument lists (no shell), in their own process groups, under time limits; Pillow decompression-bomb limits stay at their defaults.
- The gateway caps API request bodies at 2 MB (bytes go straight to S3); the console nginx caps `/api/` at 1 MB and sends CSP, `X-Content-Type-Options`, `Referrer-Policy` and `Permissions-Policy`, with `server_tokens off`.
- CORS: an explicit origin list, not `*`.
- **Response headers:** API responses carry `Cache-Control: no-store` by default (routes such as immutable renditions opt in to caching), `X-Frame-Options: DENY`, `Cross-Origin-Resource-Policy: same-origin`, `nosniff`, `Referrer-Policy` and `Permissions-Policy`, each exactly once (the proxies hide upstream copies instead of duplicating them). Neither nginx reveals its version.
- **Console CSP** (one included snippet, so `location` blocks cannot silently drop headers): scripts and styles from the console origin only (no `unsafe-inline`), images, media and `connect-src` limited to the console and the object-store origin (`MEDIA_ORIGINS`), `object-src 'none'`, `frame-ancestors 'none'`; plus `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Embedder-Policy: credentialless`, `Cross-Origin-Resource-Policy: same-origin`.
- **No source disclosure:** production bundles use hidden source maps that are deleted from the image, and nginx answers 404 for any `.map` path.
- **Concurrency-safe state changes:** deleting an asset is a guarded `UPDATE … WHERE status <> 'deleted'`, so concurrent deletes release the storage budget exactly once (integration test `test_concurrent_deletes_release_storage_once`).
- **SQL:** every query goes through SQLAlchemy expressions or bound parameters; the only formatted statement (`SET LOCAL statement_timeout`) takes an `int()`. Search text is passed to OpenSearch as a query value, never as query syntax, and escaped for `LIKE` in the PostgreSQL fallback.

## Secrets and configuration
- `validate_for_runtime` **refuses to start** a `staging`/`production` deployment that still uses well-known development secrets (JWT secret, database or MinIO passwords).
- Secrets come from the environment (`.env` locally, git-ignored; Kubernetes `Secret` in `k8s/`). `.env.example` contains only placeholders.
- Logs redact `Authorization` headers, passwords, tokens and presigned-URL signatures.
- **Release archives:** `make package` builds the shareable ZIP from the files git would publish (tracked or not ignored), so `.env`, `node_modules` and local data can never be included. It refuses to finish if any packaged file contains a JWT, a private key or an AWS access key. k6 runs never export `setup_data`, which holds bearer tokens (`safeSummary` in `tests/load/lib.js`).
- **If a `.env` or token ever leaves the machine:** rotate `JWT_SECRET` (this invalidates every issued token at the next restart), then the database, object-store and administrator passwords if they are used anywhere other than one local stack. Git history holds neither `.env` nor any token (checked 2026-12-12).
- The console keeps the access token in `sessionStorage` (cleared when the tab closes), never in `localStorage`; an ESLint rule forbids `localStorage`.

## Supply chain
- Python dependencies are pinned; `pip-audit` runs in CI. Status at the time of writing: **no known vulnerabilities** (after upgrading FastAPI/Starlette, PyJWT, python-multipart, Pillow and OpenTelemetry in this change).
- npm: `package-lock.json` is committed and installed with `npm ci`. `npm audit --omit=dev` reports **0 vulnerabilities** in production dependencies; 7 moderate findings remain in development-only tooling, which does not ship in the nginx image.
- Containers run as a non-root user (`appuser`); images are multi-stage, so build tools are not in the runtime image.

## Known gaps (not done)
- No refresh tokens or revocation list: logout is client-side and tokens expire after 60 minutes.
- No per-object encryption keys (relies on S3 server-side encryption configured at the bucket).
- DAST (OWASP ZAP, below) is run on demand, not yet in CI; no container image scanning in CI yet.
- Infrastructure ports (PostgreSQL, Redis, MinIO console, OpenSearch) are published on the host for local development only; the Kubernetes manifests do not expose them.

## Dynamic scan (OWASP ZAP)

Run against the full local stack with `docker compose --profile security run --rm <service>`; reports land in `security/reports/` (git-ignored).

| Scan | Service | Target | Result |
|---|---|---|---|
| Console baseline (spider + passive) | `zap-baseline` | console nginx | 66 rules pass, **0 fail**; 2 informational |
| API, unauthenticated (passive + active, from OpenAPI) | `zap-api` | API gateway | 119 rules pass, **0 warnings, 0 fail** |
| API, authenticated (passive + active, bearer token on every request) | `zap-authenticated-api` | API gateway | 119 rules pass, **0 warnings, 0 fail** |

The authenticated scan (`security/zap-authenticated.sh`) signs in as a **disposable scan workspace** (`SMAS_ADMIN_EMAIL` / `SMAS_ADMIN_PASSWORD` in `.env`), because the active scan sends destructive and malformed requests. It honours `Retry-After` if login throttling kicks in, which it does right after the unauthenticated scan has fuzzed `/auth/login`.

Issues the first runs found, all fixed: duplicated security headers through the proxies, missing COOP/COEP/CORP on the console, CORP `same-site` instead of `same-origin` on the API, and the SSE endpoint missing its `text/event-stream` content type in the OpenAPI document. The two remaining informational items are intended: content-hashed bundles are cacheable for a year (`immutable`), and ZAP notes that the console is a single-page application.
