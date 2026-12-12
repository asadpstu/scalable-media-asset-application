"""S3-compatible object storage adapter.

Two timeout profiles: the request path (``api``) uses short connect/read
timeouts and few retries so a slow S3 cannot pin API threads; workers use long
timeouts and adaptive retries for multi-GB transfers. A circuit breaker fails
fast on the request path after consecutive dependency errors.
"""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path
from typing import Any, Literal

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import get_settings
from app.core.errors import DependencyUnavailable
from app.core.metrics import STORAGE_BREAKER_STATE, STORAGE_LATENCY, STORAGE_OPERATIONS

NOT_FOUND_CODES = {"404", "NoSuchKey", "NotFound", "NoSuchUpload"}



UNVERSIONED = {"", "v1", "null"}  # "v1": this application's marker for an unversioned bucket


def version_args(version: str | None) -> dict[str, str]:
    """Pin reads to the version recorded in the catalog when the bucket is versioned.

    Object keys are never rewritten (each upload and derived output gets a new key),
    so on an unversioned bucket the key alone identifies the bytes; on a versioned one
    the recorded VersionId does, even if the key is later overwritten.
    """
    return {} if not version or version in UNVERSIONED else {"VersionId": version}

class CircuitBreaker:
    """Consecutive-failure breaker: closed → open (fail fast) → half-open probe."""

    def __init__(self, threshold: int, reset_seconds: float) -> None:
        self.threshold = threshold
        self.reset_seconds = reset_seconds
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def before(self) -> None:
        with self._lock:
            if self._opened_at is None:
                return
            if time.monotonic() - self._opened_at >= self.reset_seconds:
                return  # half-open: allow a probe
            raise DependencyUnavailable("Object storage is temporarily unavailable", code="storage_unavailable")

    def success(self) -> None:
        with self._lock:
            self._failures = 0
            if self._opened_at is not None:
                self._opened_at = None
                STORAGE_BREAKER_STATE.set(0)

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                self._opened_at = time.monotonic()
                STORAGE_BREAKER_STATE.set(1)


def is_not_found(exc: Exception) -> bool:
    return isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in NOT_FOUND_CODES


class StorageService:
    def __init__(self, profile: Literal["api", "worker"] = "api") -> None:
        settings = get_settings()
        self.settings = settings
        self.profile = profile
        if profile == "api":
            timeouts = {
                "connect_timeout": settings.s3_api_connect_timeout_seconds,
                "read_timeout": settings.s3_api_read_timeout_seconds,
                "retries": {"max_attempts": settings.s3_api_max_attempts, "mode": "standard"},
            }
        else:
            timeouts = {
                "connect_timeout": 5,
                "read_timeout": settings.s3_worker_read_timeout_seconds,
                "retries": {"max_attempts": settings.s3_worker_max_attempts, "mode": "adaptive"},
            }
        common: dict[str, Any] = {
            "aws_access_key_id": settings.s3_access_key,
            "aws_secret_access_key": settings.s3_secret_key,
            "region_name": settings.s3_region,
            "config": Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                max_pool_connections=64,
                **timeouts,
            ),
        }
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint_url, **common)
        # Presigning is local computation; the public endpoint is what browsers reach.
        self.public_client = boto3.client("s3", endpoint_url=settings.s3_public_endpoint_url, **common)
        self.breaker = CircuitBreaker(settings.s3_breaker_failure_threshold, settings.s3_breaker_reset_seconds)
        self.transfer_config = TransferConfig(
            multipart_threshold=64 * 1024 * 1024,
            multipart_chunksize=64 * 1024 * 1024,
            max_concurrency=8,
            use_threads=True,
        )

    @property
    def bucket(self) -> str:
        return self.settings.s3_bucket

    # ------------------------------------------------------------------
    def _call(self, operation: str, fn, *args, **kwargs):
        """Run one S3 call with metrics, breaker and a domain error on outage."""
        if self.profile == "api":
            self.breaker.before()
        started = time.perf_counter()
        try:
            result = fn(*args, **kwargs)
        except ClientError as exc:
            STORAGE_OPERATIONS.labels(operation, "not_found" if is_not_found(exc) else "error").inc()
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
            if status >= 500 or exc.response.get("Error", {}).get("Code") in {"SlowDown", "ServiceUnavailable"}:
                self.breaker.failure()
                raise DependencyUnavailable("Object storage error", code="storage_unavailable") from exc
            self.breaker.success()
            raise
        except BotoCoreError as exc:  # connect/read timeouts, endpoint errors
            STORAGE_OPERATIONS.labels(operation, "error").inc()
            self.breaker.failure()
            raise DependencyUnavailable("Object storage unreachable", code="storage_unavailable") from exc
        else:
            STORAGE_OPERATIONS.labels(operation, "success").inc()
            self.breaker.success()
            return result
        finally:
            STORAGE_LATENCY.labels(operation).observe(time.perf_counter() - started)

    # --- metadata ------------------------------------------------------
    def object_exists(self, bucket: str, key: str) -> bool:
        try:
            self._call("head", self.client.head_object, Bucket=bucket, Key=key)
            return True
        except ClientError as exc:
            if is_not_found(exc):
                return False
            raise

    def head(self, key: str, bucket: str | None = None, version: str | None = None) -> dict[str, Any]:
        response = self._call("head", self.client.head_object, Bucket=bucket or self.bucket, Key=key,
                              **version_args(version))
        return {
            "size_bytes": int(response.get("ContentLength", 0)),
            "etag": str(response.get("ETag", "")).strip('"') or None,
            "content_type": response.get("ContentType") or "application/octet-stream",
            "cache_control": response.get("CacheControl"),
            "version_id": response.get("VersionId") or "v1",
            "last_modified": response.get("LastModified"),
            # x-amz-meta-sha256 is client-declared at upload start, so it is deliberately not
            # exposed here: integrity comes only from hashing the bytes (sha256_object).
        }

    def sha256_object(self, key: str, bucket: str | None = None, version: str | None = None,
                      chunk_size: int = 8 * 1024 * 1024) -> tuple[str, int]:
        """Stream the stored bytes once and hash them (no local copy). Returns (hex digest, size)."""
        digest, size = hashlib.sha256(), 0
        body = self.get_object(key, bucket=bucket, version=version)["Body"]
        try:
            for chunk in body.iter_chunks(chunk_size=chunk_size):
                digest.update(chunk)
                size += len(chunk)
        finally:
            body.close()
        return digest.hexdigest(), size

    # --- writes --------------------------------------------------------
    def put_bytes(
        self,
        key: str,
        body: bytes,
        content_type: str,
        metadata: dict[str, str] | None = None,
        *,
        bucket: str | None = None,
        cache_control: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "Bucket": bucket or self.bucket,
            "Key": key,
            "Body": body,
            "ContentType": content_type,
            "Metadata": metadata or {},
        }
        if cache_control:
            params["CacheControl"] = cache_control
        response = self._call("put", self.client.put_object, **params)
        return {"etag": str(response.get("ETag", "")).strip('"') or None, "version_id": response.get("VersionId") or "v1"}

    def upload_file(
        self,
        source: str | Path,
        key: str,
        content_type: str,
        metadata: dict[str, str] | None = None,
        *,
        bucket: str | None = None,
        cache_control: str | None = None,
    ) -> dict[str, Any]:
        selected = bucket or self.bucket
        extra: dict[str, Any] = {"ContentType": content_type, "Metadata": metadata or {}}
        if cache_control:
            extra["CacheControl"] = cache_control
        self._call(
            "upload_file", self.client.upload_file, str(source), selected, key, ExtraArgs=extra,
            Config=self.transfer_config,
        )
        return self.head(key, selected)

    def download_file(self, key: str, destination: str | Path, bucket: str | None = None,
                      version: str | None = None) -> None:
        self._call(
            "download_file", self.client.download_file, bucket or self.bucket, key, str(destination),
            ExtraArgs=version_args(version) or None, Config=self.transfer_config,
        )

    def get_object(self, key: str, byte_range: str | None = None, bucket: str | None = None,
                   version: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"Bucket": bucket or self.bucket, "Key": key, **version_args(version)}
        if byte_range:
            params["Range"] = byte_range
        return self._call("get", self.client.get_object, **params)

    def delete_object(self, key: str, bucket: str | None = None) -> None:
        self._call("delete", self.client.delete_object, Bucket=bucket or self.bucket, Key=key)

    # --- multipart -----------------------------------------------------
    def start_multipart_upload(
        self,
        key: str,
        content_type: str,
        *,
        cache_control: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        params: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "ContentType": content_type,
            "Metadata": metadata or {},
        }
        if cache_control:
            params["CacheControl"] = cache_control
        return self._call("multipart_create", self.client.create_multipart_upload, **params)["UploadId"]

    def part_url(self, key: str, upload_id: str, part_number: int) -> str:
        return self.public_client.generate_presigned_url(
            "upload_part",
            Params={"Bucket": self.bucket, "Key": key, "UploadId": upload_id, "PartNumber": part_number},
            ExpiresIn=self.settings.presigned_upload_ttl_seconds,
        )

    def list_uploaded_parts(self, key: str, upload_id: str) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        marker = 0
        while True:
            response = self._call(
                "multipart_list_parts", self.client.list_parts,
                Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumberMarker=marker,
            )
            for item in response.get("Parts", []):
                parts.append(
                    {
                        "part_number": int(item["PartNumber"]),
                        "etag": str(item["ETag"]).strip('"'),
                        "size_bytes": int(item.get("Size", 0)),
                    }
                )
            if not response.get("IsTruncated"):
                return parts
            marker = int(response.get("NextPartNumberMarker", 0))

    def complete_multipart_upload(self, key: str, upload_id: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
        normalized = [
            {"PartNumber": int(item["PartNumber"]), "ETag": f'"{str(item["ETag"]).strip(chr(34))}"'}
            for item in sorted(parts, key=lambda value: int(value["PartNumber"]))
        ]
        self._call(
            "multipart_complete", self.client.complete_multipart_upload,
            Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": normalized},
        )
        return self.head(key)

    def abort_multipart_upload(self, key: str, upload_id: str) -> None:
        try:
            self._call("multipart_abort", self.client.abort_multipart_upload, Bucket=self.bucket, Key=key, UploadId=upload_id)
        except ClientError as exc:
            if not is_not_found(exc):  # already aborted/completed: idempotent
                raise

    def list_multipart_uploads(self, prefix: str = "") -> list[dict[str, Any]]:
        response = self._call("multipart_list", self.client.list_multipart_uploads, Bucket=self.bucket, Prefix=prefix)
        return [
            {"key": item["Key"], "upload_id": item["UploadId"], "initiated": item.get("Initiated")}
            for item in response.get("Uploads", [])
        ]

    # --- presigning ----------------------------------------------------
    def download_url(self, key: str, filename: str | None = None, bucket: str | None = None,
                     expires_in: int | None = None, version: str | None = None) -> str:
        params: dict[str, Any] = {"Bucket": bucket or self.bucket, "Key": key, **version_args(version)}
        if filename:
            safe = "".join(ch for ch in filename if ch.isprintable() and ch not in '"\\;')[:200] or "download"
            params["ResponseContentDisposition"] = f'attachment; filename="{safe}"'
        return self.public_client.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=expires_in or self.settings.presigned_download_ttl_seconds
        )

    def preview_url(self, key: str, bucket: str | None = None, version: str | None = None) -> str:
        return self.public_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket or self.bucket, "Key": key, "ResponseContentDisposition": "inline",
                    **version_args(version)},
            ExpiresIn=self.settings.presigned_download_ttl_seconds,
        )

    def processing_url(self, key: str, bucket: str | None = None, version: str | None = None) -> str:
        """Internal signed URL for FFmpeg/FFprobe range reads without local copies."""
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket or self.bucket, "Key": key, **version_args(version)},
            ExpiresIn=max(self.settings.presigned_download_ttl_seconds, self.settings.processing_source_url_ttl_seconds),
        )

    # --- admin ---------------------------------------------------------
    def ensure_bucket(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)

    def ping(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return True
        except Exception:
            return False


_instances: dict[str, StorageService] = {}
_lock = threading.Lock()


def get_storage(profile: Literal["api", "worker"] = "api") -> StorageService:
    with _lock:
        if profile not in _instances:
            _instances[profile] = StorageService(profile)
        return _instances[profile]
