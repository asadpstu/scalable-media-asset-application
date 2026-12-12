import { Activity, Boxes, CheckCircle2, Clock3, HardDrive, RefreshCw, Server, Upload } from "lucide-react";
import type { PageProps } from "@/entities";
import type { ReadyStatus } from "@/entities";
import { request } from "@/shared/api/client";
import { bytesParts, formatBytes, formatDuration, formatNumber, humanize, relativeTime, serviceName } from "@/shared/lib/format";
import { useAsync, useThrottledEffect } from "@/shared/lib/useAsync";
import {
  Alert,
  BarList,
  Button,
  Card,
  EmptyState,
  InfoTip,
  Meter,
  PageHeader,
  Progress,
  SkeletonRows,
  Stat,
  StatusBadge,
  StatusDot,
} from "@/shared/ui";
import { tenancyApi } from "@/entities/tenancy/api";
import { assetsApi } from "@/entities/asset/api";
import { pipelinesApi } from "@/entities/pipeline/api";
import { usePipelineEvents } from "@/entities/pipeline/PipelineEvents";

const TERMINAL = /^pipeline\.(completed|failed|cancelled|dead_lettered|started|queued)$/;

export function OverviewPage({ token, navigate }: PageProps) {
  // Independent panels: one failing dependency must not blank the whole page.
  const statistics = useAsync(() => assetsApi.statistics(token), [token]);
  const usage = useAsync(() => tenancyApi.usage(token), [token]);
  const summary = useAsync(() => pipelinesApi.summary(token), [token]);
  const runs = useAsync(() => pipelinesApi.list(token, 8), [token]);
  const ready = useAsync(() => request<ReadyStatus>("/health/ready"), []);

  // Live: refresh the run panels when a run starts or finishes.
  const { events } = usePipelineEvents();
  const lifecycle = events.filter((event) => TERMINAL.test(event.type)).length;
  useThrottledEffect(() => {
    void summary.reload();
    void runs.reload();
    void statistics.reload();
  }, lifecycle);

  const refreshAll = () => Promise.all([statistics.reload(), usage.reload(), summary.reload(), runs.reload(), ready.reload()]);
  const refreshing = statistics.refreshing || summary.refreshing || runs.refreshing;
  const [storageValue, storageUnit] = bytesParts(statistics.data?.total_bytes);
  const active = (summary.data?.running ?? 0) + (summary.data?.queued ?? 0);
  const failed = (summary.data?.failed ?? 0) + (summary.data?.dead_lettered ?? 0);
  const byType = Object.entries(statistics.data?.by_type ?? {}).sort((a, b) => b[1] - a[1]);
  const byStatus = Object.entries(statistics.data?.by_status ?? {}).sort((a, b) => b[1] - a[1]);
  const components = Object.entries(ready.data?.components ?? {});
  const healthy = components.filter(([, component]) => component.healthy).length;
  const greeting = "Overview";

  return (
    <>
      <PageHeader
        title={greeting}
        actions={
          <>
            <Button icon={RefreshCw} onClick={() => void refreshAll()} loading={refreshing}>Refresh</Button>
            <Button variant="primary" icon={Upload} onClick={() => navigate({ page: "upload" })}>Upload media</Button>
          </>
        }
      />

      <div className="stat-grid">
        <Stat
          label="Assets"
          icon={Boxes}
          value={formatNumber(statistics.data?.total)}
          loading={statistics.loading}
          note={statistics.data ? `${formatNumber(statistics.data.by_status.available ?? 0)} available` : undefined}
          info="All assets in this workspace: uploads and everything derived from them (clips, thumbnails, frames)."
        />
        <Stat
          label="Storage used"
          icon={HardDrive}
          tone="accent"
          value={storageValue}
          unit={storageUnit}
          loading={statistics.loading}
          note={usage.data ? `of ${formatBytes(usage.data.storage_limit_bytes)} workspace limit` : undefined}
        />
        <Stat
          label="Processing now"
          icon={Activity}
          tone="info"
          value={formatNumber(active)}
          unit={active === 1 ? "run" : "runs"}
          loading={summary.loading}
          note={summary.data ? `${formatNumber(summary.data.running)} running · ${formatNumber(summary.data.queued)} queued` : undefined}
        />
        <Stat
          label="Completed (last hour)"
          icon={CheckCircle2}
          tone="success"
          value={formatNumber(summary.data?.throughput_last_hour)}
          unit="runs"
          loading={summary.loading}
          note={summary.data ? `Average ${formatDuration(summary.data.average_duration_seconds)} per run` : undefined}
          info="Processing runs that finished successfully in the past 60 minutes."
        />
      </div>

      {failed > 0 && (
        <Alert
          tone="warning"
          title={`${formatNumber(failed)} processing ${failed === 1 ? "run needs" : "runs need"} attention`}
          action={<Button size="sm" onClick={() => navigate({ page: "pipelines" })}>Review</Button>}
        >
          Failed runs keep their completed outputs. You can retry them from Processing.
        </Alert>
      )}

      <div className="grid-2">
        <Card title="Assets by type" icon={Boxes} info="Select a type to open it in the asset browser.">
          {statistics.loading ? <SkeletonRows rows={4} height={28} /> : statistics.error ? <Alert tone="danger">{statistics.error}</Alert> : (
            <BarList
              data={byType.map(([key, value]) => ({ key, label: humanize(key), value }))}
              emptyText="No assets yet. Upload media to get started."
              onSelect={(type) => navigate({ page: "assets", id: `type:${type}` })}
            />
          )}
        </Card>
        <Card title="Assets by status" icon={CheckCircle2}>
          {statistics.loading ? <SkeletonRows rows={4} height={28} /> : (
            <BarList data={byStatus.map(([key, value]) => ({ key, label: <StatusBadge status={key} />, value }))} emptyText="No assets yet." />
          )}
        </Card>
      </div>

      <div className="grid-2">
        <Card
          title="Workspace limits"
          icon={Clock3}
          info="Limits keep one workspace from slowing down others. Requests over the rate limit are refused with a retry time, and the console retries them for you."
          subtitle={usage.data && usage.data.enforcement_state !== "normal" ? <StatusBadge status={usage.data.enforcement_state} /> : undefined}
        >
          {usage.loading ? <SkeletonRows rows={3} height={40} /> : usage.error ? <Alert tone="danger">{usage.error}</Alert> : usage.data && (
            <div className="stack">
              <Meter label="Storage" used={usage.data.storage_bytes} limit={usage.data.storage_limit_bytes} format={formatBytes} />
              <Meter label="Uploads in progress" used={usage.data.active_uploads} limit={usage.data.active_upload_limit} />
              <Meter label="Processing runs in progress" used={usage.data.active_pipelines} limit={usage.data.active_pipeline_limit} />
              <div className="kv-inline">
                <span>Request rate <InfoTip>Sustained requests per second, with a short burst allowance above it.</InfoTip></span>
                <strong className="num">{formatNumber(usage.data.requests_per_second_limit)} req/s · burst {formatNumber(usage.data.burst_limit)}</strong>
              </div>
            </div>
          )}
        </Card>

        <Card
          title="Service health"
          icon={Server}
          info="Readiness of every dependency. In degraded mode the console keeps working with reduced features (for example, search falls back to the database)."
          subtitle={ready.data ? `${healthy} of ${components.length} healthy` : undefined}
          actions={ready.data && <StatusBadge status={ready.data.mode === "normal" ? "healthy" : "degraded"} />}
        >
          {ready.loading ? <SkeletonRows rows={4} height={28} /> : ready.error ? <Alert tone="danger">Health check unavailable: {ready.error}</Alert> : (
            <ul className="health-list">
              {components.map(([name, component]) => (
                <li key={name}>
                  <StatusDot tone={component.healthy ? "success" : "danger"}>{serviceName(name)}</StatusDot>
                  <span className="muted num">{component.healthy ? (component.latency_ms != null ? `${Math.round(component.latency_ms)} ms` : "Ready") : "Unavailable"}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card
        title="Recent processing runs"
        icon={Activity}
        flush
        actions={<Button size="sm" variant="ghost" onClick={() => navigate({ page: "pipelines" })}>View all</Button>}
      >
        {runs.loading ? (
          <div className="card__body"><SkeletonRows rows={4} /></div>
        ) : !runs.data?.length ? (
          <EmptyState icon={Activity} title="No processing runs yet" action={<Button variant="primary" icon={Upload} onClick={() => navigate({ page: "upload" })}>Upload media</Button>}>
            Uploading a video starts processing automatically.
          </EmptyState>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Run</th><th>Status</th><th>Progress</th><th>Started</th></tr>
              </thead>
              <tbody>
                {runs.data.map((run) => (
                  <tr key={run.id} data-clickable="true" tabIndex={0} onClick={() => navigate({ page: "pipelines", id: run.id })} onKeyDown={(event) => event.key === "Enter" && navigate({ page: "pipelines", id: run.id })}>
                    <td>
                      <div style={{ fontWeight: 560 }}>{run.name}</div>
                      <div className="muted text-sm">{run.current_stage ? humanize(run.current_stage) : humanize(run.pipeline_type)}</div>
                    </td>
                    <td><StatusBadge status={run.status} /></td>
                    <td style={{ minWidth: 140 }}><Progress value={run.progress} size="sm" valueLabel={`${Math.round(run.progress)}%`} /></td>
                    <td className="muted" title={new Date(run.created_at).toLocaleString()}>{relativeTime(run.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
}
