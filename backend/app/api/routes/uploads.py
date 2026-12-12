"""Resumable multipart uploads (browser → S3 directly via presigned part URLs)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Path, Response, status

from app.api.deps import CurrentPrincipal, Database
from app.schemas import (
    UploadComplete,
    UploadCompleteResponse,
    UploadCreate,
    UploadCreateResponse,
    UploadPart,
    UploadPartComplete,
    UploadPartRequest,
    UploadSessionOut,
)
from app.services import uploads

router = APIRouter(prefix="/uploads", tags=["Uploads"])


@router.post("", response_model=UploadCreateResponse, status_code=status.HTTP_201_CREATED,
             summary="Create a resumable multipart upload (reserves quota)")
def create_upload(request: UploadCreate, principal: CurrentPrincipal, db: Database,
                  response: Response) -> UploadCreateResponse:
    created = uploads.create_upload(db, principal, request)
    response.headers["Location"] = f"/api/v1/uploads/{created.upload_id}"
    return created


@router.get("/{upload_id}", response_model=UploadSessionOut, summary="Upload state and completed parts (resume)")
def get_upload(upload_id: str, principal: CurrentPrincipal, db: Database) -> UploadSessionOut:
    return uploads.get_upload(db, principal, upload_id)


@router.post("/{upload_id}/part-urls", summary="Presigned URLs for missing parts")
def part_urls(upload_id: str, request: UploadPartRequest, principal: CurrentPrincipal, db: Database) -> dict[str, Any]:
    return uploads.part_urls(db, principal, upload_id, request.part_numbers)


@router.put("/{upload_id}/parts/{part_number}", response_model=UploadPart, summary="Record one completed part ETag")
def record_part(upload_id: str, request: UploadPartComplete, principal: CurrentPrincipal, db: Database,
                part_number: int = Path(ge=1, le=10_000)) -> UploadPart:
    return uploads.record_part(db, principal, upload_id, part_number, request)


@router.post("/{upload_id}/pause", response_model=UploadSessionOut, summary="Pause an upload")
def pause(upload_id: str, principal: CurrentPrincipal, db: Database) -> UploadSessionOut:
    return uploads.set_paused(db, principal, upload_id, True)


@router.post("/{upload_id}/resume", response_model=UploadSessionOut, summary="Resume a paused upload")
def resume(upload_id: str, principal: CurrentPrincipal, db: Database) -> UploadSessionOut:
    return uploads.set_paused(db, principal, upload_id, False)


@router.post("/{upload_id}/complete", response_model=UploadCompleteResponse,
             summary="Verify, durably register the asset and start processing (idempotent)")
def complete(upload_id: str, request: UploadComplete, principal: CurrentPrincipal, db: Database) -> UploadCompleteResponse:
    return uploads.complete_upload(db, principal, upload_id, request)


@router.delete("/{upload_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response, response_model=None,
               summary="Abort an incomplete upload and release its reservation")
def abort(upload_id: str, principal: CurrentPrincipal, db: Database) -> Response:
    uploads.abort_upload(db, principal, upload_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
