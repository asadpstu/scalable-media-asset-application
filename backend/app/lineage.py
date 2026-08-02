"""Bidirectional transformation-lineage queries and cycle prevention."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import Asset, Transformation, TransformationInput, TransformationOutput, User
from .schemas import AssetOut, LineageEdge, LineageGraph, LineageNode


class LineageService:
    """Query the authoritative PostgreSQL lineage graph.

    Direct edges are normalized through transformation input/output tables. A
    recursive CTE traverses those indexed edges at request time. The API bounds
    depth and node count so one pathological graph cannot monopolize a database
    connection. A graph read model can be added later without changing this API.
    """

    graph_node_limit = 600

    def assert_asset(self, db: Session, user: User, asset_id: str) -> Asset:
        """Return a tenant-owned asset or raise a neutral not-found error."""
        asset = db.get(Asset, asset_id)
        if asset is None or asset.tenant_id != user.tenant_id or asset.status == "deleted":
            raise ValueError("Asset not found")
        return asset

    def ancestors(
        self, db: Session, user: User, asset_id: str, max_depth: int
    ) -> list[LineageNode]:
        """Return all upstream assets ordered by their shortest distance."""
        self.assert_asset(db, user, asset_id)
        sql = text(
            """
            WITH RECURSIVE graph(asset_id, depth, path) AS (
              SELECT input.asset_id, 1, ARRAY[:asset_id, input.asset_id]::varchar[]
              FROM transformation_outputs AS output
              JOIN transformations AS transformation
                ON transformation.id = output.transformation_id
              JOIN transformation_inputs AS input
                ON input.transformation_id = output.transformation_id
              WHERE output.asset_id = :asset_id
                AND transformation.tenant_id = :tenant_id
              UNION ALL
              SELECT input.asset_id, graph.depth + 1, graph.path || input.asset_id
              FROM graph
              JOIN transformation_outputs AS output
                ON output.asset_id = graph.asset_id
              JOIN transformations AS transformation
                ON transformation.id = output.transformation_id
              JOIN transformation_inputs AS input
                ON input.transformation_id = output.transformation_id
              WHERE graph.depth < :max_depth
                AND transformation.tenant_id = :tenant_id
                AND NOT input.asset_id = ANY(graph.path)
            )
            SELECT asset_id, MIN(depth) AS depth
            FROM graph
            GROUP BY asset_id
            ORDER BY depth, asset_id
            LIMIT :node_limit
            """
        )
        rows = db.execute(
            sql,
            {
                "asset_id": asset_id,
                "tenant_id": user.tenant_id,
                "max_depth": max_depth,
                "node_limit": self.graph_node_limit,
            },
        ).mappings().all()
        return self._nodes(db, user.tenant_id, rows)

    def descendants(
        self, db: Session, user: User, asset_id: str, max_depth: int
    ) -> list[LineageNode]:
        """Return all downstream assets ordered by their shortest distance."""
        self.assert_asset(db, user, asset_id)
        sql = text(
            """
            WITH RECURSIVE graph(asset_id, depth, path) AS (
              SELECT output.asset_id, 1, ARRAY[:asset_id, output.asset_id]::varchar[]
              FROM transformation_inputs AS input
              JOIN transformations AS transformation
                ON transformation.id = input.transformation_id
              JOIN transformation_outputs AS output
                ON output.transformation_id = input.transformation_id
              WHERE input.asset_id = :asset_id
                AND transformation.tenant_id = :tenant_id
              UNION ALL
              SELECT output.asset_id, graph.depth + 1, graph.path || output.asset_id
              FROM graph
              JOIN transformation_inputs AS input
                ON input.asset_id = graph.asset_id
              JOIN transformations AS transformation
                ON transformation.id = input.transformation_id
              JOIN transformation_outputs AS output
                ON output.transformation_id = input.transformation_id
              WHERE graph.depth < :max_depth
                AND transformation.tenant_id = :tenant_id
                AND NOT output.asset_id = ANY(graph.path)
            )
            SELECT asset_id, MIN(depth) AS depth
            FROM graph
            GROUP BY asset_id
            ORDER BY depth, asset_id
            LIMIT :node_limit
            """
        )
        rows = db.execute(
            sql,
            {
                "asset_id": asset_id,
                "tenant_id": user.tenant_id,
                "max_depth": max_depth,
                "node_limit": self.graph_node_limit,
            },
        ).mappings().all()
        return self._nodes(db, user.tenant_id, rows)

    def graph(
        self, db: Session, user: User, asset_id: str, max_depth: int
    ) -> LineageGraph:
        """Return assets and enriched transformation edges around one focus asset."""
        focus = self.assert_asset(db, user, asset_id)
        ancestor_nodes = self.ancestors(db, user, asset_id, max_depth)
        descendant_nodes = self.descendants(db, user, asset_id, max_depth)
        ids = {
            focus.id,
            *(node.id for node in ancestor_nodes),
            *(node.id for node in descendant_nodes),
        }
        assets = list(
            db.scalars(
                select(Asset).where(
                    Asset.id.in_(ids),
                    Asset.tenant_id == user.tenant_id,
                    Asset.status != "deleted",
                )
            )
        )

        rows = db.execute(
            select(
                Transformation.id,
                Transformation.transformation_type,
                Transformation.transformation_version,
                Transformation.parameters,
                Transformation.code_version,
                Transformation.container_image,
                Transformation.created_at,
                TransformationInput.asset_id.label("source_asset_id"),
                TransformationOutput.asset_id.label("target_asset_id"),
            )
            .join(
                TransformationInput,
                TransformationInput.transformation_id == Transformation.id,
            )
            .join(
                TransformationOutput,
                TransformationOutput.transformation_id == Transformation.id,
            )
            .where(
                Transformation.tenant_id == user.tenant_id,
                TransformationInput.asset_id.in_(ids),
                TransformationOutput.asset_id.in_(ids),
            )
            .order_by(Transformation.created_at)
        ).all()
        edges = [
            LineageEdge(
                transformation_id=row.id,
                source_asset_id=row.source_asset_id,
                target_asset_id=row.target_asset_id,
                transformation_type=row.transformation_type,
                transformation_version=row.transformation_version,
                parameters=row.parameters,
                code_version=row.code_version,
                container_image=row.container_image,
                created_at=row.created_at,
            )
            for row in rows
        ]
        truncated = (
            len(ancestor_nodes) >= self.graph_node_limit
            or len(descendant_nodes) >= self.graph_node_limit
        )
        return LineageGraph(
            focus_asset_id=asset_id,
            nodes=[AssetOut.model_validate(asset) for asset in assets],
            edges=edges,
            truncated=truncated,
            max_depth=max_depth,
        )

    def would_create_cycle(
        self,
        db: Session,
        user: User,
        input_asset_ids: list[str],
        output_asset_ids: list[str],
    ) -> bool:
        """Return true when adding any input→output edge would close a cycle."""
        if set(input_asset_ids).intersection(output_asset_ids):
            return True
        for output_id in output_asset_ids:
            descendants = {node.id for node in self.descendants(db, user, output_id, 64)}
            if descendants.intersection(input_asset_ids):
                return True
        return False

    def preferred_preview_asset(
        self, db: Session, user: User, asset_id: str
    ) -> Asset:
        """Choose the most useful image preview in an asset's descendant graph."""
        focus = self.assert_asset(db, user, asset_id)
        if focus.media_type.startswith("image/"):
            return focus
        descendants = self.descendants(db, user, asset_id, 5)
        ordered_types = ["thumbnail", "annotated_image", "extracted_frame", "derived_visualization"]
        by_id = {node.id: node for node in descendants}
        for asset_type in ordered_types:
            candidate_id = next(
                (node.id for node in descendants if node.asset_type == asset_type), None
            )
            if candidate_id:
                candidate = db.get(Asset, candidate_id)
                if candidate and candidate.tenant_id == user.tenant_id:
                    return candidate
        return focus

    @staticmethod
    def _nodes(db: Session, tenant_id: str, rows: list[dict]) -> list[LineageNode]:
        ids = [row["asset_id"] for row in rows]
        assets = (
            {
                asset.id: asset
                for asset in db.scalars(
                    select(Asset).where(
                        Asset.id.in_(ids),
                        Asset.tenant_id == tenant_id,
                        Asset.status != "deleted",
                    )
                )
            }
            if ids
            else {}
        )
        return [
            LineageNode(
                id=row["asset_id"],
                depth=row["depth"],
                filename=assets[row["asset_id"]].filename,
                asset_type=assets[row["asset_id"]].asset_type,
                media_type=assets[row["asset_id"]].media_type,
                status=assets[row["asset_id"]].status,
            )
            for row in rows
            if row["asset_id"] in assets
        ]


lineage_service = LineageService()
