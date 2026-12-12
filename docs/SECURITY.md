# Security

## Authentication and authorization
- **Passwords:** bcrypt with a per-user salt; inputs capped at 72 bytes (bcrypt's limit, enforced by the schema). Unknown users are checked against a dummy hash so response timing does not reveal which emails exist.
- **Login throttling:** fixed windows in Redis, 10 attempts per 5 minutes **per IP and per email** independently.
- **Client address cannot be spoofed:** uvicorn honours `X-Forwarded-For` only from the two proxy hops (`FORWARDED_ALLOW_IPS`: the console nginx and the API gateway at fixed addresses), never `*`. A client-written `X-Forwarded-For` therefore cannot pick a fresh IP to slip past the per-IP login limit (verified: requests with rotating forged addresses were still throttled by real address).
- **Access tokens:** JWT (PyJWT) with HS256 by default; `iss`, `aud`, `exp` and `iat` are validated. Lifetime is **15 minutes** (`JWT_EXPIRATION_MINUTES`, capped at 60). Each token names its session. The principal (user active, tenant state, session not revoked) is re-checked on every request through a 30 s cache, and a revocation also evicts that cache, so a disabled user or revoked session loses access at its next request.
- **Refresh tokens and sessions** (`auth_sessions`, migration 0011):
  - Format and storage: an opaque `rt1.<session>.<generation>.<secret>`. Only its SHA-256 is stored.
  - Rotation: every refresh rotates it. Presenting an already-rotated token outside a 10 s grace window (for two tabs refreshing at once) is treated as theft: the whole session is revoked and the event audited (`auth.refresh_reuse_detected`).
  - Expiry: sessions end after 24 h idle or 7 days absolute.
  - Browser handling: browsers receive the token only as an `HttpOnly; Secure; SameSite=Strict` cookie scoped to `/api/v1/auth`. Cookie-authenticated calls also require `X-Requested-With: smas-console`, a header a cross-site form cannot send (CSRF).
  - Verified in the browser: the end-to-end suite checks the cookie's flags, and that page scripts cannot read it (`document.cookie`).
- **Sign-out:** `POST /auth/logout` ends the current session; `DELETE /auth/sessions/{id}` ends one of the caller's other sessions (someone else's returns 404); `POST /auth/logout-all` ends all of them. A password change revokes every session of the user and issues a fresh one to the caller. Each takes effect at the next request of the affected tokens: the end-to-end suite signs a second browser out and watches its next request fail.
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
- Every FFmpeg/FFprobe input is restricted to local files (`-protocol_whitelist file`, enforced in `run_media_command`). A crafted upload such as an HLS or DASH playlist cannot make a worker open HTTP, RIST or any other network connection, which closes a server-side request forgery path. FFmpeg 7.1 already declines network segments in a local playlist; the whitelist makes the guarantee independent of each format reader. A test runs real FFprobe against a local listener: without the restriction a network input connects, and through `run_media_command` neither a network input nor a playlist pointing to one does.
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
- The console keeps the 15-minute access token in memory and `sessionStorage` (cleared when the tab closes), never in `localStorage`; the refresh token never reaches JavaScript (HttpOnly cookie). An ESLint rule allows `localStorage` only in the preferences module, which stores UI choices (theme, sidebar), never credentials.

## Supply chain
- Python dependencies are pinned; `pip-audit` runs in CI. Status at the time of writing: **no known vulnerabilities**.
- npm: lockfiles are committed and installed with `npm ci`, with exact versions for every direct dependency. `npm audit` (development tooling included) reports **0 vulnerabilities** for the console and for the end-to-end suite (2026-12-12).
- **Release images** (`.github/workflows/release.yml`, details in [DEPLOYMENT.md](DEPLOYMENT.md#release-pipeline-githubworkflowsreleaseyml)):
  - The image is pushed by digest and scanned with Trivy. A CRITICAL or fixable HIGH finding fails the release. The image build applies Debian's security updates (`apt-get upgrade`).
  - **Accepted exceptions** (`backend/security/vulnerability-exceptions.json`, expiring 2027-01-12): three CRITICAL CVEs that Debian 13 has not fixed yet. Two are in mbedTLS (CVE-2026-115490, CVE-2026-116375), present only because FFmpeg links librist; they are unreachable because inputs are local files only. One is in libxml2 (CVE-2026-6653), a crash on crafted XML that could at worst fail one job in a non-root, memory-limited worker. Each exception lapses as soon as a fix is released, and the gate also fails once one expires.
  - It gets an SPDX SBOM (gated on completeness), SLSA build provenance and an SBOM attestation, and a keyless cosign signature.
  - `scripts/deploy-verified.sh` verifies the signature (certificate identity = this repository's release workflow) and both attestations, then deploys only `@sha256`-pinned images from allow-listed registries.
  - CI also runs Trivy's configuration scan and actionlint. Every GitHub Action is pinned to a commit SHA.
- Containers run as a non-root user (`appuser`); images are multi-stage, so build tools are not in the runtime image.

## Known gaps (not done)
- No per-object encryption keys (relies on S3 server-side encryption configured at the bucket).
- DAST (OWASP ZAP, below) is run on demand, not yet in CI.
- The release pipeline has never run against a real registry and cluster: it stops at its first gate until `IMAGE_REGISTRY` is configured, so signing and attestation are validated statically only.
- No multi-factor authentication and no single sign-on.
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
