"""Closure table vs recursive CTE: query-shape benchmark on PostgreSQL.

Builds graphs in an isolated scratch schema (dropped afterwards) with the same
key and index shapes as ``transformation_inputs/outputs`` and ``lineage_closure``,
then times "all descendants" and "all ancestors" both ways.

    docker compose -f docker-compose.test.yml run --rm backend-tests \
        python -m tests.perf.bench_lineage

Numbers are for the machine they ran on; record them with the environment.
"""
from __future__ import annotations

import statistics
import time

from sqlalchemy import create_engine, text

from app.core.config import get_settings

SCHEMA = "bench_lineage"
RUNS = 15

DDL = f"""
DROP SCHEMA IF EXISTS {SCHEMA} CASCADE;
CREATE SCHEMA {SCHEMA};
SET search_path TO {SCHEMA};
CREATE TABLE edges (parent_id bigint NOT NULL, child_id bigint NOT NULL, PRIMARY KEY (parent_id, child_id));
CREATE INDEX ix_edges_child ON edges (child_id, parent_id);
CREATE TABLE closure (ancestor_id bigint, descendant_id bigint, min_depth int NOT NULL,
                      PRIMARY KEY (ancestor_id, descendant_id));
CREATE INDEX ix_closure_anc ON closure (ancestor_id, min_depth, descendant_id);
CREATE INDEX ix_closure_desc ON closure (descendant_id, min_depth, ancestor_id);
"""

CTE_DESC = """
WITH RECURSIVE walk(id, depth) AS (
    SELECT child_id, 1 FROM edges WHERE parent_id = :root
    UNION
    SELECT e.child_id, w.depth + 1 FROM edges e JOIN walk w ON e.parent_id = w.id
) SELECT count(DISTINCT id) FROM walk
"""
CTE_ANC = """
WITH RECURSIVE walk(id, depth) AS (
    SELECT parent_id, 1 FROM edges WHERE child_id = :leaf
    UNION
    SELECT e.parent_id, w.depth + 1 FROM edges e JOIN walk w ON e.child_id = w.id
) SELECT count(DISTINCT id) FROM walk
"""
CLOSURE_DESC = "SELECT count(*) FROM closure WHERE ancestor_id = :root"
CLOSURE_ANC = "SELECT count(*) FROM closure WHERE descendant_id = :leaf"
CLOSURE_PAGE = "SELECT descendant_id FROM closure WHERE ancestor_id = :root ORDER BY min_depth, descendant_id LIMIT 100"


def build(conn, shape: str) -> tuple[int, int]:
    conn.execute(text(f"TRUNCATE {SCHEMA}.edges, {SCHEMA}.closure"))
    if shape == "chain-500":  # long derivation history
        conn.execute(text(f"INSERT INTO {SCHEMA}.edges SELECT g, g + 1 FROM generate_series(1, 500) g"))
        root, leaf = 1, 501
    elif shape == "fanout-20k":  # one video -> 20,000 extracted frames, each with a thumbnail
        conn.execute(text(f"INSERT INTO {SCHEMA}.edges SELECT 1, g FROM generate_series(2, 20001) g"))
        conn.execute(text(f"INSERT INTO {SCHEMA}.edges SELECT g, g + 20000 FROM generate_series(2, 20001) g"))
        root, leaf = 1, 40001
    else:  # diamonds-200: 200 stacked diamonds (many paths, few nodes)
        conn.execute(text(f"""INSERT INTO {SCHEMA}.edges
            SELECT 3*g, 3*g+1 FROM generate_series(0,199) g UNION ALL SELECT 3*g, 3*g+2 FROM generate_series(0,199) g
            UNION ALL SELECT 3*g+1, 3*g+3 FROM generate_series(0,199) g UNION ALL SELECT 3*g+2, 3*g+3 FROM generate_series(0,199) g"""))
        root, leaf = 0, 600
    conn.execute(text(f"""INSERT INTO {SCHEMA}.closure
        WITH RECURSIVE r(a, d, depth) AS (
            SELECT parent_id, child_id, 1 FROM {SCHEMA}.edges
            UNION SELECT r.a, e.child_id, r.depth + 1 FROM r JOIN {SCHEMA}.edges e ON e.parent_id = r.d)
        SELECT a, d, min(depth) FROM r GROUP BY a, d"""))
    conn.execute(text(f"ANALYZE {SCHEMA}.edges; ANALYZE {SCHEMA}.closure"))
    return root, leaf


def timed(conn, sql: str, **params) -> tuple[float, float, int]:
    conn.execute(text(f"SET search_path TO {SCHEMA}"))
    samples, result = [], 0
    for _ in range(RUNS):
        start = time.perf_counter()
        rows = conn.execute(text(sql), params).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
        result = rows[0][0] if len(rows) == 1 else len(rows)
    samples.sort()
    return statistics.median(samples), samples[int(len(samples) * 0.95) - 1], result


def main() -> None:
    engine = create_engine(get_settings().database_url)
    with engine.begin() as conn:
        conn.execute(text(DDL))
    print("| graph | query | recursive CTE p50 / p95 (ms) | closure p50 / p95 (ms) | rows |\n|---|---|---|---|---|")
    try:
        for shape in ("chain-500", "fanout-20k", "diamonds-200"):
            with engine.begin() as conn:
                root, leaf = build(conn, shape)
                closure_rows = conn.execute(text(f"SELECT count(*) FROM {SCHEMA}.closure")).scalar_one()
            with engine.connect() as conn:
                for label, cte, closure, params in (
                    ("descendants", CTE_DESC, CLOSURE_DESC, {"root": root}),
                    ("ancestors", CTE_ANC, CLOSURE_ANC, {"leaf": leaf}),
                ):
                    c50, c95, n1 = timed(conn, cte, **params)
                    k50, k95, n2 = timed(conn, closure, **params)
                    assert n1 == n2, (shape, label, n1, n2)
                    print(f"| {shape} ({closure_rows:,} closure rows) | all {label} | {c50:.2f} / {c95:.2f} | {k50:.2f} / {k95:.2f} | {n1:,} |")
                p50, p95, _ = timed(conn, CLOSURE_PAGE, root=root)
                print(f"| {shape} | first page (100) by depth, closure only | n/a | {p50:.2f} / {p95:.2f} | 100 |")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))


if __name__ == "__main__":
    main()
