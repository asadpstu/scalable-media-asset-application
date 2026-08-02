"""S3-compatible object storage adapter with immutable-cache policies."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from .config import get_settings
from .observability import observe_storage_operation


class StorageService:
    """Encapsulate S3-compatible upload, delivery, and range operations."""

    def __init__(self) -> None:
        settings = get_settings()
        self.settings = settings
        common: dict[str, Any] = {
            "aws_access_key_id": settings.s3_access_key,
            "aws_secret_access_key": settings.s3_secret_key,
            "region_name": settings.s3_region,
            "config": Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 4, "mode": "adaptive"},
                connect_timeout=3,
                read_timeout=60,
            ),
        }
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint_url, **common)
        self.public_client = boto3.client(
            "s3", endpoint_url=settings.s3_public_endpoint_url, **common
        )

    @property
    def bucket(self) -> str:
        return self.settings.s3_bucket

    def object_exists(self, bucket: str, key: str) -> bool:
        try:
            with observe_storage_operation("head"):
                self.client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

    def head(self, key: str, bucket: str | None = None) -> dict[str, Any]:
        selected_bucket = bucket or self.bucket
        with observe_storage_operation("head"):
            response = self.client.head_object(Bucket=selected_bucket, Key=key)
        return {
            "size_bytes": int(response.get("ContentLength", 0)),
            "etag": str(response.get("ETag", "")).strip('"') or None,
            "content_type": response.get("ContentType") or "application/octet-stream",
            "cache_control": response.get("CacheControl"),
            "version_id": response.get("VersionId") or "v1",
            "last_modified": response.get("LastModified"),
        }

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
        selected_bucket = bucket or self.bucket
        params: dict[str, Any] = {
            "Bucket": selected_bucket,
            "Key": key,
            "Body": body,
            "ContentType": content_type,
            "Metadata": metadata or {},
        }
        if cache_control:
            params["CacheControl"] = cache_control
        with observe_storage_operation("put"):
            response = self.client.put_object(**params)
        return {
            "etag": str(response.get("ETag", "")).strip('"') or None,
            "version_id": response.get("VersionId") or "v1",
        }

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
        selected_bucket = bucket or self.bucket
        extra_args: dict[str, Any] = {
            "ContentType": content_type,
            "Metadata": metadata or {},
        }
        if cache_control:
            extra_args["CacheControl"] = cache_control
        with observe_storage_operation("upload_file"):
            self.client.upload_file(
                str(source), selected_bucket, key, ExtraArgs=extra_args
            )
        return self.head(key, selected_bucket)

    def download_file(
        self, key: str, destination: str | Path, bucket: str | None = None
    ) -> None:
        with observe_storage_operation("download_file"):
            self.client.download_file(bucket or self.bucket, key, str(destination))

    def get_object(
        self,
        key: str,
        byte_range: str | None = None,
        bucket: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"Bucket": bucket or self.bucket, "Key": key}
        if byte_range:
            params["Range"] = byte_range
        with observe_storage_operation("get"):
            return self.client.get_object(**params)

    def delete_object(self, key: str, bucket: str | None = None) -> None:
        with observe_storage_operation("delete"):
            self.client.delete_object(Bucket=bucket or self.bucket, Key=key)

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
        with observe_storage_operation("multipart_create"):
            response = self.client.create_multipart_upload(**params)
        return response["UploadId"]

    def part_url(self, key: str, upload_id: str, part_number: int) -> str:
        return self.public_client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "UploadId": upload_id,
                "PartNumber": part_number,
            },
            ExpiresIn=self.settings.presigned_upload_ttl_seconds,
        )

    def list_uploaded_parts(self, key: str, upload_id: str) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        marker = 0
        while True:
            with observe_storage_operation("multipart_list_parts"):
                response = self.client.list_parts(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    PartNumberMarker=marker,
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
                break
            marker = int(response.get("NextPartNumberMarker", 0))
        return parts

    def complete_multipart_upload(
        self, key: str, upload_id: str, parts: list[dict[str, Any]]
    ) -> dict[str, Any]:
        normalized = []
        for item in sorted(parts, key=lambda value: int(value["PartNumber"])):
            etag = str(item["ETag"]).strip('"')
            normalized.append({"PartNumber": int(item["PartNumber"]), "ETag": f'"{etag}"'})
        with observe_storage_operation("multipart_complete"):
            response = self.client.complete_multipart_upload(
                Bucket=self.bucket,
                Key=key,
                UploadId=upload_id,
                MultipartUpload={"Parts": normalized},
            )
        metadata = self.head(key)
        metadata["location"] = response.get("Location")
        return metadata

    def abort_multipart_upload(self, key: str, upload_id: str) -> None:
        with observe_storage_operation("multipart_abort"):
            self.client.abort_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id
            )

    def download_url(
        self,
        key: str,
        filename: str | None = None,
        bucket: str | None = None,
    ) -> str:
        params: dict[str, Any] = {"Bucket": bucket or self.bucket, "Key": key}
        if filename:
            safe = filename.replace('"', "")
            params["ResponseContentDisposition"] = f'attachment; filename="{safe}"'
        return self.public_client.generate_presigned_url(
            "get_object",
            Params=params,
            ExpiresIn=self.settings.presigned_download_ttl_seconds,
        )

    def processing_url(self, key: str, bucket: str | None = None) -> str:
        """Return an internal signed source URL suitable for FFmpeg/FFprobe workers."""
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket or self.bucket, "Key": key},
            ExpiresIn=max(
                self.settings.presigned_download_ttl_seconds,
                self.settings.processing_source_url_ttl_seconds,
            ),
        )

    def preview_url(self, key: str, bucket: str | None = None) -> str:
        return self.public_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": bucket or self.bucket,
                "Key": key,
                "ResponseContentDisposition": "inline",
            },
            ExpiresIn=self.settings.presigned_download_ttl_seconds,
        )

    def ping(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return True
        except Exception:
            return False


storage = StorageService()
