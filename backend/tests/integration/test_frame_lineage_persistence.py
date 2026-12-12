"""Frame assets: one retry-safe extract_frames transformation with closure rows."""
import uuid
from pathlib import Path

from PIL import Image
from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.models import (
    Asset,
    AssetStatus,
    LineageClosure,
    PipelineExecution,
    Tenant,
    TenantQuota,
    Transformation,
    TransformationInput,
    TransformationOutput,
)
from app.processing import persistence
from app.processing.frames import FrameArtifact

_finalize_frame_assets = persistence.finalize_frame_assets


def test_frame_assets_share_one_retry_safe_transformation(
    tmp_path: Path, monkeypatch, clean_state
) -> None:
    suffix = uuid.uuid4().hex
    with SessionLocal() as db:
        tenant = Tenant(name=f"frame-test-{suffix}")
        db.add(tenant)
        db.flush()
        db.add(
            TenantQuota(
                tenant_id=tenant.id,
                max_storage_bytes=1024**4,
                max_frames_per_pipeline=100,
            )
        )
        source = Asset(
            tenant_id=tenant.id,
            asset_type="raw_video",
            media_type="video/mp4",
            filename="source.mp4",
            bucket="media-assets",
            object_key=f"{tenant.id}/source.mp4",
            status=AssetStatus.AVAILABLE.value,
            size_bytes=1024,
        )
        db.add(source)
        db.flush()
        execution = PipelineExecution(
            tenant_id=tenant.id,
            source_asset_id=source.id,
            name="frame persistence test",
            pipeline_type="standard_media_ingestion",
            parameters={"frame_extraction_mode": "every_second"},
        )
        db.add(execution)
        db.commit()
        db.refresh(source)
        db.refresh(execution)

    artifacts: list[FrameArtifact] = []
    for index in range(1, 5):
        path = tmp_path / f"frame-{index:08d}.jpg"
        Image.new("RGB", (80, 45), (index * 30, 20, 20)).save(path, "JPEG")
        artifacts.append(FrameArtifact(path, index, float(index - 1), False))

    def fake_upload(source_path, object_key, *_args, **_kwargs):
        return {"etag": f"etag-{Path(source_path).name}", "version_id": "v1"}

    monkeypatch.setattr(persistence.storage, "upload_file", fake_upload)
    monkeypatch.setattr(persistence.storage, "delete_object", lambda *_a, **_k: None)
    monkeypatch.setattr(persistence, "update_job", lambda *_a, **_k: None)
    monkeypatch.setattr(persistence, "invalidate_asset_cache", lambda *_a, **_k: None)

    summary = {
        "mode": "every_second",
        "interval_seconds": 1.0,
        "estimated_frame_count": 4,
        "actual_frame_count": 4,
        "strategy": "single_pass_ffmpeg_sequence",
    }
    first = _finalize_frame_assets(execution, source, artifacts, summary, "job-id")
    second = _finalize_frame_assets(execution, source, artifacts, summary, "job-id")
    assert [asset.id for asset in first] == [asset.id for asset in second]

    with SessionLocal() as db:
        transformation = db.scalar(
            select(Transformation).where(
                Transformation.execution_id == execution.id,
                Transformation.transformation_type == "extract_frames",
            )
        )
        assert transformation is not None
        assert transformation.parameters["actual_frame_count"] == 4
        assert db.scalar(
            select(func.count()).select_from(TransformationInput).where(
                TransformationInput.transformation_id == transformation.id,
                TransformationInput.asset_id == source.id,
            )
        ) == 1
        outputs = list(
            db.scalars(
                select(TransformationOutput)
                .where(TransformationOutput.transformation_id == transformation.id)
                .order_by(TransformationOutput.ordinal)
            )
        )
        assert [edge.ordinal for edge in outputs] == [0, 1, 2, 3]
        assert len({edge.asset_id for edge in outputs}) == 4
        frame_rows = list(
            db.scalars(
                select(Asset).where(
                    Asset.tenant_id == tenant.id,
                    Asset.asset_type == "extracted_frame",
                )
            )
        )
        assert len(frame_rows) == 4
        assert all(row.status == AssetStatus.AVAILABLE.value for row in frame_rows)

        closure = db.scalar(
            select(func.count()).select_from(LineageClosure).where(LineageClosure.ancestor_id == source.id)
        )
        assert closure == 4  # retry did not duplicate closure rows
