import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Box,
  CheckCircle2,
  Clock3,
  Cpu,
  FileOutput,
  PauseCircle,
  Play,
  RefreshCw,
  RotateCcw,
  ServerCog,
  XCircle,
} from "lucide-react";
import { api } from "../api";
import { AssetPreview, EmptyState, MetricCard, ProgressBar, StatusPill } from "../components/Common";
import type {
  PipelineDetail,
  PipelineEvent,
  PipelineExecution,
  FrameExtractionMode,
  PipelineSummary,
  ProcessedClipMode,
} from "../types";
import { usePipelineStream } from "../usePipelineStream";

interface PipelinesPageProps {
  token: string;
  initialExecutionId?: string;
  onOpenLineage: (assetId: string) => void;
}

const STAGES = [
  ["verification", "Verify"],
  ["metadata_extraction", "Probe"],
  ["processed_clip", "Clip"],
  ["frame_extraction", "Frames"],
  ["derived_images", "Derive"],
  ["visualization", "Visualize"],
  ["search_indexing", "Index"],
  ["finalization", "Finish"],
] as const;

export function PipelinesPage({ token, initialExecutionId, onOpenLineage }: PipelinesPageProps) {
  const [executions, setExecutions] = useState<PipelineExecution[]>([]);
  const [selectedId, setSelectedId] = useState(initialExecutionId ?? "");
  const [detail, setDetail] = useState<PipelineDetail | null>(null);
  const [summary, setSummary] = useState<PipelineSummary | null>(null);
  const [error, setError] = useState("");
  const { events, connected, reconnecting } = usePipelineStream(token);

  useEffect(() => {
    if (initialExecutionId) setSelectedId(initialExecutionId);
  }, [initialExecutionId]);

  const refresh = useCallback(async () => {
    try {
      const [runs, metrics] = await Promise.all([
        api<PipelineExecution[]>("/pipeline-executions?limit=150", token),
        api<PipelineSummary>("/pipeline-summary", token),
      ]);
      setExecutions(runs);
      setSummary(metrics);
      if (!selectedId && runs[0]) setSelectedId(runs[0].id);
      if (selectedId) setDetail(await api<PipelineDetail>(`/pipeline-executions/${selectedId}`, token));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to load pipelines");
    }
  }, [selectedId, token]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 6000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    if (!selectedId) return;
    const relevant = events.some((event) => event.execution_id === selectedId);
    if (relevant) void refresh();
  }, [events, refresh, selectedId]);

  const selectedExecution = executions.find((run) => run.id === selectedId) ?? detail?.execution;
  const selectedEvents = useMemo(
    () => events.filter((event) => !selectedId || event.execution_id === selectedId).slice(-80).reverse(),
    [events, selectedId],
  );

  const action = async (kind: "retry" | "cancel") => {
    if (!selectedId) return;
    setError("");
    try {
      await api(`/pipeline-executions/${selectedId}/${kind}`, token, { method: "POST" });
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : `Unable to ${kind} execution`);
    }
  };

  return (
    <div className="page-stack">
      <section className="page-intro">
        <div>
          <span className="eyebrow">REAL-TIME OPERATIONS</span>
          <h2>Pipeline Live View</h2>
          <p>Every stage below is driven by persisted worker jobs and real FFmpeg/Pillow outputs. SSE reconnects from the last durable event ID.</p>
        </div>
        <div className={`stream-chip ${connected ? "connected" : ""}`}><span />{connected ? "SSE live" : reconnecting ? "Reconnecting" : "Offline"}</div>
      </section>

      <div className="metric-grid six">
        <MetricCard label="Running" value={summary?.running ?? 0} icon={<Activity />} />
        <MetricCard label="Queued" value={summary?.queued ?? 0} icon={<Clock3 />} />
        <MetricCard label="Completed" value={summary?.completed ?? 0} icon={<CheckCircle2 />} />
        <MetricCard label="Failed" value={summary?.failed ?? 0} icon={<AlertTriangle />} />
        <MetricCard label="Throughput" value={summary?.throughput_last_hour ?? 0} note="last hour" icon={<Cpu />} />
        <MetricCard label="Avg duration" value={`${summary?.average_duration_seconds ?? 0}s`} note={`${summary?.worker_concurrency ?? 0} worker slots`} icon={<ServerCog />} />
      </div>

      {error && <div className="alert error-alert">{error}</div>}
      {executions.length === 0 ? (
        <EmptyState title="No pipeline executions" message="Upload a video with Standard ingestion. The created execution will appear here immediately." />
      ) : (
        <div className="pipeline-layout">
          <section className="surface run-list-panel">
            <div className="section-heading"><div><span className="eyebrow">EXECUTIONS</span><h3>Recent runs</h3></div><button className="icon-button" onClick={() => refresh()}><RefreshCw size={17} /></button></div>
            <div className="run-list">
              {executions.map((run) => (
                <button key={run.id} className={`run-list-item ${selectedId === run.id ? "selected" : ""}`} onClick={() => setSelectedId(run.id)}>
                  <div className="run-list-heading"><strong>{run.name}</strong><StatusPill status={run.status} /></div>
                  <span>{run.current_stage?.replaceAll("_", " ") ?? run.pipeline_type.replaceAll("_", " ")}</span>
                  <ProgressBar compact value={run.progress} />
                  <small>{new Date(run.created_at).toLocaleString()}</small>
                </button>
              ))}
            </div>
          </section>

          <div className="pipeline-detail-stack">
            {selectedExecution && (
              <section className="surface execution-hero">
                <div>
                  <span className="eyebrow">SELECTED EXECUTION</span>
                  <h3>{selectedExecution.name}</h3>
                  <p>
                    {selectedExecution.pipeline_type.replaceAll("_", " ")}
                    {selectedExecution.pipeline_type === "standard_media_ingestion" && (
                      <> · {clipModeLabel((selectedExecution.parameters.processed_clip_mode as ProcessedClipMode | undefined) ?? "preview_30s")} · {frameModeLabel(
                        (selectedExecution.parameters.frame_extraction_mode as FrameExtractionMode | undefined) ?? "representative",
                        selectedExecution.parameters.frame_interval_seconds as number | null | undefined,
                      )}</>
                    )}
                    {" · "}<code>{selectedExecution.id}</code>
                  </p>
                </div>
                <div className="execution-actions">
                  <StatusPill status={selectedExecution.status} />
                  {(selectedExecution.status === "running" || selectedExecution.status === "queued") && <button className="secondary-button" onClick={() => action("cancel")}><PauseCircle size={16} />Cancel</button>}
                  {(selectedExecution.status === "failed" || selectedExecution.status === "cancelled") && <button className="primary-button" onClick={() => action("retry")}><RotateCcw size={16} />Retry</button>}
                </div>
                <ProgressBar value={selectedExecution.progress} />
                {selectedExecution.error_message && <div className="alert error-alert"><XCircle size={16} />{selectedExecution.error_message}</div>}
              </section>
            )}

            <section className="surface stage-flow-panel">
              <div className="section-heading"><div><span className="eyebrow">BACKEND FLOW</span><h3>Processing stages</h3></div></div>
              <StageFlow detail={detail} />
            </section>

            <div className="pipeline-lower-grid">
              <section className="surface jobs-panel">
                <div className="section-heading"><div><span className="eyebrow">DURABLE JOBS</span><h3>Stage attempts</h3></div></div>
                <div className="job-list">
                  {(detail?.jobs ?? []).map((job) => (
                    <div className="job-row" key={job.id}>
                      <div className="job-icon">{job.status === "completed" ? <CheckCircle2 /> : job.status === "failed" ? <AlertTriangle /> : <Activity />}</div>
                      <div><strong>{job.stage.replaceAll("_", " ")}</strong><small>{job.worker_name ?? "worker pending"} · retry {job.retry_count}</small></div>
                      <StatusPill status={job.status} />
                      <span>{Number(job.metrics.duration_seconds ?? 0).toFixed(2)}s</span>
                    </div>
                  ))}
                  {!detail?.jobs.length && <p className="muted">Jobs will appear when the worker accepts the execution.</p>}
                </div>
              </section>

              <section className="surface event-panel">
                <div className="section-heading"><div><span className="eyebrow">EVENT STREAM</span><h3>Latest activity</h3></div></div>
                <div className="event-list">
                  {selectedEvents.map((event) => <EventRow event={event} key={event.id} />)}
                  {selectedEvents.length === 0 && <p className="muted">Waiting for durable pipeline events…</p>}
                </div>
              </section>
            </div>

            <section className="surface outputs-panel">
              <div className="section-heading"><div><span className="eyebrow">REAL OUTPUTS</span><h3>Derived assets</h3></div><span>{detail?.derived_assets.length ?? 0} generated</span></div>
              <div className="output-grid">
                {(detail?.derived_assets ?? []).map((asset) => (
                  <button key={asset.id} className="output-card" onClick={() => onOpenLineage(asset.id)}>
                    <AssetPreview asset={asset} token={token} />
                    <div><strong>{asset.filename}</strong><span>{asset.asset_type.replaceAll("_", " ")}</span></div>
                    <FileOutput size={17} />
                  </button>
                ))}
                {!detail?.derived_assets.length && <div className="outputs-placeholder"><Box /><p>Derived objects will appear here as soon as each stage uploads and registers them.</p></div>}
              </div>
            </section>
          </div>
        </div>
      )}
    </div>
  );
}

function StageFlow({ detail }: { detail: PipelineDetail | null }) {
  const jobsByStage = new Map((detail?.jobs ?? []).map((job) => [job.stage, job]));
  return (
    <div className="stage-flow">
      {STAGES.map(([stage, label], index) => {
        const job = jobsByStage.get(stage);
        const executionDone = detail?.execution.status === "completed";
        const clipDisabled =
          stage === "processed_clip" &&
          detail?.execution.pipeline_type === "standard_media_ingestion" &&
          detail.execution.parameters.processed_clip_mode === "none";
        const status = clipDisabled
          ? "skipped"
          : job?.status ?? (detail?.execution.current_stage === stage ? "running" : executionDone ? "skipped" : "queued");
        return (
          <React.Fragment key={stage}>
            <div className={`stage-node stage-${status}`}>
              <div>{status === "completed" ? <CheckCircle2 /> : status === "failed" ? <AlertTriangle /> : status === "running" ? <Activity /> : <Clock3 />}</div>
              <strong>{label}</strong>
              <span>{job ? `${job.progress}%` : status === "skipped" ? "not required" : "waiting"}</span>
            </div>
            {index < STAGES.length - 1 && <div className={`stage-connector ${status === "completed" ? "complete" : ""}`}><i /></div>}
          </React.Fragment>
        );
      })}
    </div>
  );
}

function EventRow({ event }: { event: PipelineEvent }) {
  const Icon = event.type.includes("failed") ? AlertTriangle : event.type.includes("completed") ? CheckCircle2 : event.type.includes("cancel") ? XCircle : Activity;
  return (
    <div className="event-row">
      <Icon size={16} />
      <div><strong>{event.type.replaceAll(".", " · ")}</strong><span>{event.stage?.replaceAll("_", " ") ?? String(event.status ?? "")}</span></div>
      <time>{new Date(event.occurred_at).toLocaleTimeString()}</time>
    </div>
  );
}

function frameModeLabel(mode: FrameExtractionMode, interval?: number | null): string {
  return ({
    representative: "3 representative frames",
    every_second: "1 frame/second",
    custom_interval: `1 frame/${interval ?? "?"}s`,
    every_frame: "all source frames",
    none: "no frames",
  } as Record<FrameExtractionMode, string>)[mode];
}

function clipModeLabel(mode: ProcessedClipMode): string {
  return ({
    preview_3s: "3-second processed preview",
    preview_30s: "30-second processed preview",
    full: "full-duration optimized copy",
    none: "processed clip disabled",
  } as Record<ProcessedClipMode, string>)[mode];
}
