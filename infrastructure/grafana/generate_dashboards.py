"""Generate Grafana dashboards from code so queries track metric names.

Run: python3 infrastructure/grafana/generate_dashboards.py
"""
from __future__ import annotations

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}
OUT = Path(__file__).parent / "dashboards"


class Board:
    def __init__(self) -> None:
        self.panels: list[dict] = []
        self.y = 0
        self.x = 0
        self.row_h = 0

    def row(self, title: str) -> None:
        self._newline()
        self.panels.append({"type": "row", "title": title, "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": self.y}, "id": len(self.panels) + 1, "panels": []})
        self.y += 1

    def _newline(self) -> None:
        if self.x:
            self.y += self.row_h
        self.x, self.row_h = 0, 0

    def panel(self, kind: str, title: str, targets: list[tuple[str, str]], w: int = 8, h: int = 8, unit: str = "short", **extra) -> None:
        if self.x + w > 24:
            self._newline()
        self.panels.append({
            "id": len(self.panels) + 1,
            "type": kind,
            "title": title,
            "datasource": DS,
            "gridPos": {"h": h, "w": w, "x": self.x, "y": self.y},
            "fieldConfig": {"defaults": {"unit": unit, **extra.pop("defaults", {})}, "overrides": []},
            "options": extra.pop("options", {"legend": {"displayMode": "list", "placement": "bottom"}} if kind == "timeseries" else {}),
            "targets": [{"refId": chr(65 + i), "expr": expr, "legendFormat": legend, "datasource": DS} for i, (expr, legend) in enumerate(targets)],
            **extra,
        })
        self.x += w
        self.row_h = max(self.row_h, h)

    def stat(self, title: str, expr: str, unit: str = "short", w: int = 4, thresholds: list[tuple[str, float | None]] | None = None) -> None:
        steps = [{"color": c, "value": v} for c, v in (thresholds or [("green", None)])]
        self.panel("stat", title, [(expr, "")], w=w, h=4, unit=unit,
                   defaults={"thresholds": {"mode": "absolute", "steps": steps}},
                   options={"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "graphMode": "area"})


def dashboard(uid: str, title: str, board: Board, description: str) -> dict:
    return {
        "uid": uid, "title": title, "description": description, "schemaVersion": 39, "version": 1,
        "editable": False, "tags": ["media-server"], "time": {"from": "now-1h", "to": "now"}, "refresh": "15s",
        "timezone": "browser", "panels": board.panels, "templating": {"list": []}, "annotations": {"list": []},
    }


def overview() -> dict:
    b = Board()
    b.row("Service level (99.9% availability objective)")
    b.stat("Availability (1h)", "1 - media:http_errors:ratio_rate1h", "percentunit", thresholds=[("red", None), ("orange", 0.995), ("green", 0.999)])
    b.stat("Request rate", "media:http_requests:rate5m", "reqps")
    b.stat("p99 latency (all routes)", "histogram_quantile(0.99, sum by (le) (rate(media_server_http_request_duration_seconds_bucket[5m])))", "s",
           thresholds=[("green", None), ("orange", 0.25), ("red", 1)])
    b.stat("Load shed / s", "sum(rate(media_server_http_load_shed_total[5m]))", "reqps", thresholds=[("green", None), ("red", 0.1)])
    b.stat("API replicas up", 'sum(up{job="media-api"})', thresholds=[("red", None), ("orange", 2), ("green", 3)])
    b.stat("Error budget burn (1h)", "media:http_errors:ratio_rate1h / 0.001", "x", thresholds=[("green", None), ("orange", 6), ("red", 14.4)])
    b.row("Traffic")
    b.panel("timeseries", "Requests by status class", [('sum by (code) (label_replace(rate(media_server_http_requests_total[1m]), "code", "${1}xx", "status", "(.).."))', "{{code}}")], w=12, unit="reqps")
    b.panel("timeseries", "Latency p50 / p95 / p99", [
        (f"histogram_quantile({q}, sum by (le) (rate(media_server_http_request_duration_seconds_bucket[5m])))", f"p{int(q * 100)}") for q in (0.5, 0.95, 0.99)
    ], w=12, unit="s")
    b.panel("timeseries", "p99 by route (top 8)", [("topk(8, media:http_latency_p99:5m)", "{{route}}")], w=12, unit="s")
    b.panel("timeseries", "In-flight requests per replica", [("media_server_http_inflight_requests", "{{instance}}")], w=12)
    b.row("Data layer")
    b.panel("timeseries", "DB pool utilisation", [("media_server_db_pool_checked_out / clamp_min(media_server_db_pool_capacity, 1)", "{{instance}}")], unit="percentunit")
    b.panel("timeseries", "DB query p95 by operation", [("histogram_quantile(0.95, sum by (le, operation) (rate(media_server_db_query_duration_seconds_bucket[5m])))", "{{operation}}")], unit="s")
    b.panel("timeseries", "Cache hit ratio", [('sum by (cache) (rate(media_server_cache_operations_total{result="hit"}[5m])) / clamp_min(sum by (cache) (rate(media_server_cache_operations_total{result=~"hit|miss"}[5m])), 1e-9)', "{{cache}}")], unit="percentunit")
    b.panel("timeseries", "Lineage query p95", [("histogram_quantile(0.95, sum by (le, direction) (rate(media_server_lineage_query_duration_seconds_bucket[5m])))", "{{direction}}")], unit="s")
    b.panel("timeseries", "Search latency p95 by backend", [("histogram_quantile(0.95, sum by (le, backend) (rate(media_server_search_duration_seconds_bucket[5m])))", "{{backend}}")], unit="s")
    b.panel("timeseries", "Delivery decisions", [("sum by (mode) (rate(media_server_delivery_decisions_total[5m]))", "{{mode}}")], unit="reqps")
    b.row("Object storage")
    b.panel("timeseries", "S3 latency p95 by operation", [("histogram_quantile(0.95, sum by (le, operation) (rate(media_server_storage_operation_duration_seconds_bucket[5m])))", "{{operation}}")], w=12, unit="s")
    b.panel("timeseries", "S3 errors / breaker", [
        ('sum by (operation) (rate(media_server_storage_operations_total{result!="ok"}[5m]))', "errors {{operation}}"),
        ("max(media_server_storage_circuit_open)", "circuit open"),
    ], w=12)
    b.panel("timeseries", "Upload throughput", [("sum by (asset_type) (rate(media_server_upload_bytes_total[5m]))", "{{asset_type}}")], w=12, unit="Bps")
    b.panel("stat", "Dependencies healthy", [("min by (dependency) (media_server_dependency_healthy)", "{{dependency}}")], w=12, h=8,
            defaults={"mappings": [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"}, "1": {"text": "UP", "color": "green"}}}]},
            options={"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background"})
    return dashboard("media-platform-overview", "Media Server — Service Overview", b, "SLO, traffic, data layer and storage health.")


def pipelines() -> dict:
    b = Board()
    b.row("Asynchronous processing")
    b.stat("Outbox pending", "max(media_server_outbox_pending_events)", thresholds=[("green", None), ("orange", 100), ("red", 1000)])
    b.stat("Outbox oldest age", "max(media_server_outbox_oldest_age_seconds)", "s", thresholds=[("green", None), ("orange", 30), ("red", 120)])
    b.stat("Outbox dead", "max(media_server_outbox_dead_events)", thresholds=[("green", None), ("red", 1)])
    b.stat("Dead-lettered (24h)", "sum(increase(media_server_pipeline_dead_lettered_total[24h]))", thresholds=[("green", None), ("orange", 1)])
    b.stat("Reaped (24h)", "sum(increase(media_server_reaper_requeued_total[24h]))", thresholds=[("green", None), ("orange", 1)])
    b.stat("Active pipelines", "sum(max by (status) (media_server_pipelines{status=~\"queued|running|retrying\"}))")
    b.panel("timeseries", "Queue depth", [("max by (queue) (media_server_queue_depth)", "{{queue}}")], w=12)
    b.panel("timeseries", "Executions by outcome", [("sum by (status) (rate(media_server_pipeline_executions_total[5m]))", "{{status}}")], w=12, unit="ops")
    b.panel("timeseries", "Stage duration p95", [("histogram_quantile(0.95, sum by (le, stage) (rate(media_server_pipeline_stage_duration_seconds_bucket[15m])))", "{{stage}}")], w=12, unit="s")
    b.panel("timeseries", "Retries by reason", [("sum by (reason) (rate(media_server_pipeline_retries_total[15m]))", "{{reason}}")], w=12, unit="ops")
    b.panel("timeseries", "Frames created by mode", [("sum by (mode) (rate(media_server_frame_assets_created_total[5m]))", "{{mode}}")], w=12, unit="ops")
    b.panel("timeseries", "Frame policy rejections", [("sum by (reason) (rate(media_server_frame_extraction_rejections_total[15m]))", "{{reason}}")], w=12, unit="ops")
    b.row("Multi-tenancy")
    b.stat("Tenants throttled / suspended", "max(media_server_tenants_throttled)", thresholds=[("green", None), ("orange", 1)])
    b.stat("Worker slots in use", "sum(media_server_tenant_job_slots_in_use)")
    b.panel("timeseries", "Rejections by tenant (top 10)", [("topk(10, sum by (tenant, reason) (rate(media_server_tenant_rejections_total[5m])))", "{{tenant}} {{reason}}")], w=16, unit="reqps")
    b.panel("timeseries", "Enforcement actions", [("sum by (action) (increase(media_server_tenant_enforcement_actions_total[5m]))", "{{action}}")], w=12)
    b.panel("timeseries", "Upload failures by reason", [("sum by (reason) (rate(media_server_upload_failures_total[15m]))", "{{reason}}")], w=12, unit="ops")
    return dashboard("media-pipelines-tenancy", "Media Server — Pipelines & Tenancy", b, "Outbox, queues, workers, DLQ and tenant isolation.")


if __name__ == "__main__":
    for board in (overview(), pipelines()):
        path = OUT / f"{board['uid']}.json"
        path.write_text(json.dumps(board, indent=2) + "\n")
        print(f"wrote {path} ({len(board['panels'])} panels)")
