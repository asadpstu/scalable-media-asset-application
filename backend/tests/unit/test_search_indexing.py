"""Search is a projection: one refused document must be reported, never stop the rest."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.infra.search import INDEX_BODY, BulkIndexItemErrors, SearchService


def test_values_of_another_type_are_skipped_not_the_document() -> None:
    # free-form metadata shares one index across tenants: a type clash must not refuse documents
    assert INDEX_BODY["settings"]["index"]["mapping"]["ignore_malformed"] is True


class _Client:
    def __init__(self, response: dict) -> None:
        self.response = response
        self.indices = SimpleNamespace(exists=lambda index: True)

    def bulk(self, body: str, refresh: bool) -> dict:
        return self.response


def _asset(asset_id: str) -> SimpleNamespace:
    from datetime import UTC, datetime

    return SimpleNamespace(
        id=asset_id, tenant_id="t", asset_type="raw_video", media_type="video/mp4", filename="a.mp4",
        object_key="k", status="available", size_bytes=1, metadata_json={"robot": "arm-01"}, created_at=datetime.now(UTC),
    )


def _index(response: dict) -> SearchService:
    index = SearchService.__new__(SearchService)
    index.client = _Client(response)
    index.index = "media-assets-test"
    index.ensure_index = lambda: None  # type: ignore[method-assign]
    return index


def test_refused_documents_are_named_by_id_and_error_type_without_values() -> None:
    response = {
        "errors": True,
        "items": [
            {"index": {"_id": "ok", "status": 201}},
            {"index": {"_id": "bad", "status": 400, "error": {"type": "mapper_parsing_exception", "reason": "value 'secret-ish' ..."}}},
        ],
    }
    with pytest.raises(BulkIndexItemErrors) as caught:
        _index(response).bulk_index([_asset("ok"), _asset("bad")])
    assert caught.value.asset_ids == ["bad"]
    assert caught.value.error_types == ["mapper_parsing_exception"]
    assert "secret-ish" not in str(caught.value)


def test_a_clean_bulk_request_raises_nothing() -> None:
    _index({"errors": False, "items": [{"index": {"_id": "ok", "status": 201}}]}).bulk_index([_asset("ok")])
