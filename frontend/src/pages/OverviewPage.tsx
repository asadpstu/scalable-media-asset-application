import React, { useEffect, useState } from "react";
import {
  Activity,
  Boxes,
  Database,
  Gauge,
  GitBranch,
  HardDrive,
  Search,
  ShieldCheck,
} from "lucide-react";
import { api } from "../api";
import { MetricCard, ProgressBar, StatusPill } from "../components/Common";
import type {
  AssetStatistics,
  PipelineExecution,
  PipelineSummary,
  ReadyStatus,
  TenantUsage,
} from "../types";

export function OverviewPage({ token, onPipeline }: { token: string; onPipeline: (id: string) => void }) {
  const [statistics, setStatistics] = useState<AssetStatistics | null>(null);
  const [usage, setUsage] = useState<TenantUsage | null>(null);
  const [summary, setSummary] = useState<PipelineSummary | null>(null);
  const [runs, setRuns] = useState<PipelineExecution[]>([]);
  const [ready, setReady] = useState<ReadyStatus | null>(null);

  useEffect(() => {
    Promise.all([
      api<AssetStatistics>("/assets/statistics/summary", token),
      api<TenantUsage>("/tenant/usage", token),
      api<PipelineSummary>("/pipeline-summary", token),
      api<PipelineExecution[]>("/pipeline-executions?limit=8", token),
      fetch("/health/ready").then((response) => response.json()) as Promise<ReadyStatus>,
    ]).then(([assetStats, tenantUsage, pipelineSummary, executions, health]) => {
      setStatistics(assetStats);
      setUsage(tenantUsage);
      setSummary(pipelineSummary);
      setRuns(executions);
      setReady(health);
    }).catch(() => undefined);
  }, [token]);

  const storagePercent = usage ? (usage.storage_bytes / Math.max(usage.storage_limit_bytes, 1)) * 100 : 0;

  return (
    <div className="page-stack">
      <section className="hero-overview">
        <div>
          <span className="eyebrow">MEDIA PLATFORM CONTROL PLANE</span>
          <h2>From raw robot media to reproducible training assets.</h2>
          <p>Upload directly to S3-compatible storage, watch real processing, inspect every transformation, and deliver assets without routing 10 GB files through the API.</p>
        </div>
        <div className="hero-badge"><ShieldCheck /><div><strong>Tenant isolated</strong><span>Durable metadata · direct delivery · auditable lineage</span></div></div>
      </section>

      <div className="metric-grid four">
        <MetricCard label="Catalog assets" value={statistics?.total ?? 0} note={formatBytes(statistics?.total_bytes ?? 0)} icon={<Boxes />} />
        <MetricCard label="Active pipelines" value={(summary?.running ?? 0) + (summary?.queued ?? 0)} note={`${summary?.throughput_last_hour ?? 0} completed last hour`} icon={<Activity />} />
        <MetricCard label="Search & metadata" value="OpenSearch + PG" note="Automatic fallback" icon={<Search />} />
        <MetricCard label="Storage delivery" value="S3 / CDN ready" note="Range requests supported" icon={<HardDrive />} />
      </div>

      <div className="overview-grid">
        <section className="surface system-health-panel">
          <div className="section-heading"><div><span className="eyebrow">DEPENDENCIES</span><h3>Service health</h3></div><span className={`mode-chip ${ready?.mode}`}>{ready?.mode ?? "checking"}</span></div>
          <div className="health-grid">
            {Object.entries(ready?.components ?? {}).map(([name, healthy]) => (
              <div className="health-item" key={name}><span className={healthy ? "healthy" : "unhealthy"} /><div><strong>{name.replaceAll("_", " ")}</strong><small>{healthy ? "ready" : "degraded"}</small></div></div>
            ))}
          </div>
          <div className="architecture-strip">
            <div><Database /><strong>PostgreSQL</strong><span>source of truth</span></div><i>→</i>
            <div><GitBranch /><strong>Lineage DAG</strong><span>recursive CTE</span></div><i>→</i>
            <div><Gauge /><strong>OpenSearch</strong><span>catalog projection</span></div>
          </div>
        </section>

        <section className="surface quota-panel">
          <div className="section-heading"><div><span className="eyebrow">NOISY-NEIGHBOUR CONTROL</span><h3>Tenant quotas</h3></div></div>
          <QuotaRow label="Storage" value={`${formatBytes(usage?.storage_bytes ?? 0)} / ${formatBytes(usage?.storage_limit_bytes ?? 0)}`} percent={storagePercent} />
          <QuotaRow label="Active uploads" value={`${usage?.active_uploads ?? 0} / ${usage?.active_upload_limit ?? 0}`} percent={usage ? usage.active_uploads / Math.max(usage.active_upload_limit, 1) * 100 : 0} />
          <QuotaRow label="Active pipelines" value={`${usage?.active_pipelines ?? 0} / ${usage?.active_pipeline_limit ?? 0}`} percent={usage ? usage.active_pipelines / Math.max(usage.active_pipeline_limit, 1) * 100 : 0} />
          <div className="quota-foot">Request budget: <strong>{usage?.requests_per_minute_limit ?? 0} requests/minute</strong></div>
        </section>
      </div>

      <section className="surface recent-runs-panel">
        <div className="section-heading"><div><span className="eyebrow">LATEST AUTOMATION</span><h3>Recent processing runs</h3></div></div>
        <div className="recent-run-grid">
          {runs.map((run) => (
            <button className="recent-run-card" key={run.id} onClick={() => onPipeline(run.id)}>
              <div><StatusPill status={run.status} /><span>{new Date(run.created_at).toLocaleString()}</span></div>
              <strong>{run.name}</strong>
              <p>{run.current_stage?.replaceAll("_", " ") ?? run.pipeline_type.replaceAll("_", " ")}</p>
              <ProgressBar compact value={run.progress} />
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}

function QuotaRow({ label, value, percent }: { label: string; value: string; percent: number }) {
  return <div className="quota-row"><div><span>{label}</span><strong>{value}</strong></div><ProgressBar compact value={percent} /></div>;
}

function formatBytes(bytes: number): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}
