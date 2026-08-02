#!/bin/sh
# Initialize the local object-storage bucket in an idempotent way.
#
# CORS is configured globally on the MinIO server through
# MINIO_API_CORS_ALLOW_ORIGIN. The open-source MinIO image does not implement
# the per-bucket PutBucketCors operation used by `mc cors set`.
set -eu

: "${S3_ACCESS_KEY:?S3_ACCESS_KEY is required}"
: "${S3_SECRET_KEY:?S3_SECRET_KEY is required}"
: "${S3_BUCKET:?S3_BUCKET is required}"

MAX_ATTEMPTS="${MINIO_INIT_MAX_ATTEMPTS:-60}"
ATTEMPT=1

printf '%s\n' "[minio-init] Waiting for MinIO API..."
until mc alias set local http://minio:9000 "$S3_ACCESS_KEY" "$S3_SECRET_KEY" >/dev/null 2>&1; do
  if [ "$ATTEMPT" -ge "$MAX_ATTEMPTS" ]; then
    printf '%s\n' "[minio-init] ERROR: unable to configure MinIO alias after ${MAX_ATTEMPTS} attempts" >&2
    exit 1
  fi
  printf '%s\n' "[minio-init] attempt ${ATTEMPT}/${MAX_ATTEMPTS}"
  ATTEMPT=$((ATTEMPT + 1))
  sleep 2
done

printf '%s\n' "[minio-init] Creating bucket '${S3_BUCKET}' when absent..."
mc mb --ignore-existing "local/${S3_BUCKET}"

# Buckets remain private; clients receive time-limited presigned URLs.
printf '%s\n' "[minio-init] Enforcing private access..."
mc anonymous set none "local/${S3_BUCKET}" >/dev/null

printf '%s\n' "[minio-init] Verifying bucket access..."
mc stat "local/${S3_BUCKET}" >/dev/null
printf '%s\n' "[minio-init] Initialization completed successfully."
