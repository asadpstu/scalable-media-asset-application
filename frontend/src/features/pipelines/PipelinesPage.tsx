import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, Filter as FilterIcon, ArrowLeft, Ban, CheckCircle2, Clock3, FileOutput, GitBranch, ListTree, RefreshCw, RotateCcw, ScrollText, Settings2 } from "lucide-react";
import type { PageProps } from "@/entities";
import type { FrameExtractionMode, PipelineDetail, PipelineExecution, ProcessedClipMode, ProcessingJob } from "@/entities";
import { errorMessage } from "@/shared/api/client";
import { formatBytes, formatDateTime, formatDuration, formatNumber, formatTime, humanize, relativeTime } from "@/shared/lib/format";
import { clipModeLabel, frameModeLabel } from "@/entities/pipeline/mediaModes";
import { useAsync, useThrottledEffect } from "@/shared/lib/useAsync";
import {
  Alert,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  Identifier,
  InfoTip,
  KeyValue,
  PageHeader,
  Progress,
  Select,
  SkeletonRows,
  Stat,
  StatusBadge,
  Tabs,
  useToast,
} from "@/shared/ui";
import { AssetPreview } from "@/entities/asset/AssetPreview";
import { pipelinesApi } from "@/entities/pipeline/api";
import { usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { ACTIVE_STATUSES, RETRYABLE_STATUSES, STAGES, stageLabel } from "@/entities/pipeline/stages";

type Filter = "all" | "running" | "queued" | "completed" | "failed" | "cancelled";
const PAGE = 50;

export function PipelinesPage({ token, routeId, navigate }: PageProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const [runs, setRuns] = useState<PipelineExecution[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const summary = useAsync(() => pipelinesApi.summary(token), [token]);
  const selectedId = routeId;

  const loadRuns = useCallback(
    async (before?: string) => {
      setListLoading(true);
      try {
        const page = await pipelinesApi.list(token, PAGE, filter === "all" ? undefined : filter, before);
        setRuns((current) => (before ? [...current, ...page] : page));
        setHasMore(page.length === PAGE);
        setListError(null);
      } catch (caught) {
        setListError(errorMessage(caught, "Unable to load processing runs"));
      } finally {
        setListLoading(false);
      }
    },
    [filter, token],
  );

  useEffect(() => void loadRuns(), [loadRuns]);

  // Live: refresh the list and counts as runs progress (coalesced).
  const { events } = usePipelineEvents();
  const lastEvent = events.length ? events[events.length - 1].id : 0;
  useThrottledEffect(() => {
    void loadRuns();
    void summary.reload();
  }, lastEvent, 2000);

  const counts = summary.data;
  const tabs = [
    { value: "all" as Filter, label: "All", count: undefined as number | undefined },
    { value: "running" as Filter, label: "Running", count: counts?.running },
    { value: "queued" as Filter, label: "Queued", count: counts?.queued },
    { value: "completed" as Filter, label: "Completed", count: counts?.completed },
    { value: "failed" as Filter, label: "Failed", count: counts ? counts.failed + counts.dead_lettered : undefined },
    { value: "cancelled" as Filter, label: "Cancelled", count: counts?.cancelled },
  ];

  const select = (id?: string) => navigate({ page: "pipelines", id });

  return (
    <>
      <PageHeader
        title="Processing"
        description="Every processing run, its stages and its outputs, updated live."
        info="When a video is uploaded with full processing, a run is queued and picked up by a worker. Each stage is recorded, so a failed run can be retried without redoing completed work."
        actions={<Button icon={RefreshCw} onClick={() => { void loadRuns(); void summary.reload(); }} loading={listLoading && runs.length > 0}>Refresh</Button>}
      />

      <div className="stat-grid">
        <Stat label="Running" icon={Activity} tone="info" value={formatNumber(counts?.running)} loading={summary.loading} note={counts ? `${formatNumber(counts.worker_concurrency)} worker slots` : undefined} />
        <Stat label="Queued" icon={Clock3} value={formatNumber(counts?.queued)} loading={summary.loading} note="Waiting for a free worker" />
        <Stat label="Completed (last hour)" icon={CheckCircle2} tone="success" value={formatNumber(counts?.throughput_last_hour)} loading={summary.loading} note={counts ? `Average ${formatDuration(counts.average_duration_seconds)}` : undefined} />
        <Stat
          label="Failed"
          icon={AlertTriangle}
          tone="danger"
          value={formatNumber(counts ? counts.failed + counts.dead_lettered : 0)}
          loading={summary.loading}
          note={counts?.dead_lettered ? `${formatNumber(counts.dead_lettered)} stopped after all retries` : "All time"}
        />
      </div>

      <div className="master-detail" data-has-selection={Boolean(selectedId)}>
        <Card flush className="master-detail__list">
          <div className="run-list__filter">
            <Select
              aria-label="Filter runs by status"
              icon={FilterIcon}
              value={filter}
              onChange={(next) => setFilter(next as Filter)}
              options={tabs.map((tab) => ({ value: tab.value, label: tab.count === undefined ? `${tab.label} statuses` : tab.label, count: tab.count }))}
            />
          </div>
          {listError && <div className="card__body"><Alert tone="danger">{listError}</Alert></div>}
          {listLoading && !runs.length ? (
            <div className="card__body"><SkeletonRows rows={6} height={64} /></div>
          ) : !runs.length ? (
            <EmptyState icon={Activity} title={filter === "all" ? "No processing runs yet" : `No ${filter} runs`}>
              {filter === "all" ? "Upload a video with full processing and its run appears here immediately." : "Choose another filter to see more runs."}
            </EmptyState>
          ) : (
            <ul className="run-list" aria-label="Processing runs">
              {runs.map((run) => (
                <li key={run.id}>
                  <button type="button" className="run-item" aria-current={run.id === selectedId || undefined} onClick={() => select(run.id)}>
                    <span className="row row--between" style={{ flexWrap: "nowrap" }}>
                      <strong className="truncate">{run.name}</strong>
                      <StatusBadge status={run.status} />
                    </span>
                    {ACTIVE_STATUSES.has(run.status) && <Progress value={run.progress} size="sm" />}
                    <span className="run-item__meta">
                      <span>{ACTIVE_STATUSES.has(run.status) ? `${stageLabel(run.current_stage)} · ${Math.round(run.progress)}%` : humanize(run.pipeline_type)}</span>
                      <span title={formatDateTime(run.created_at)}>{relativeTime(run.created_at)}</span>
                    </span>
                  </button>
                </li>
              ))}
              {hasMore && (
                <li style={{ padding: 12 }}>
                  <Button block onClick={() => void loadRuns(runs[runs.length - 1]?.id)} loading={listLoading}>Load older runs</Button>
                </li>
              )}
            </ul>
          )}
        </Card>

        <div className="master-detail__detail">
          {selectedId ? (
            <RunDetail key={selectedId} token={token} id={selectedId} navigate={navigate} onBack={() => select(undefined)} onChanged={() => { void loadRuns(); void summary.reload(); }} />
          ) : (
            <Card>
              <EmptyState icon={ListTree} title="Select a run">Choose a run on the left to see its stages, outputs and live events.</EmptyState>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}

type DetailTab = "stages" | "outputs" | "events" | "settings";

function RunDetail({ token, id, navigate, onBack, onChanged }: { token: string; id: string; navigate: PageProps["navigate"]; onBack: () => void; onChanged: () => void }) {
  const toast = useToast();
  const detail = useAsync<PipelineDetail>(() => pipelinesApi.detail(token, id), [token, id]);
  const [tab, setTab] = useState<DetailTab>("stages");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const { events } = usePipelineEvents();
  const runEvents = useMemo(() => events.filter((event) => event.execution_id === id), [events, id]);
  const lastRunEvent = runEvents.length ? runEvents[runEvents.length - 1].id : 0;
  useThrottledEffect(() => void detail.reload(), lastRunEvent, 1200);

  if (detail.loading) return <Card><SkeletonRows rows={5} height={48} /></Card>;
  if (detail.error || !detail.data) {
    return (
      <Card>
        <Alert tone="danger" title="Run not found" action={<Button size="sm" onClick={onBack}>Back to list</Button>}>{detail.error ?? "This run does not exist in your workspace."}</Alert>
      </Card>
    );
  }

  const { execution, jobs, derived_assets: outputs } = detail.data;
  const live = runEvents.length ? runEvents[runEvents.length - 1] : null;
  const progress = typeof live?.execution_progress === "number" && ACTIVE_STATUSES.has(execution.status) ? live.execution_progress : execution.progress;
  const params = execution.parameters;
  const duration = execution.started_at ? ((execution.completed_at ? new Date(execution.completed_at) : new Date()).getTime() - new Date(execution.started_at).getTime()) / 1000 : null;

  const retry = async () => {
    setRetrying(true);
    try {
      await pipelinesApi.retry(token, id);
      toast.show({ tone: "info", title: "Retry queued", description: "Completed stages are reused; only the rest runs again." });
      await detail.reload();
      onChanged();
    } catch (caught) {
      toast.show({ tone: "danger", title: "Could not retry", description: errorMessage(caught, "Try again in a moment.") });
    } finally {
      setRetrying(false);
    }
  };

  const cancel = async () => {
    try {
      await pipelinesApi.cancel(token, id);
      toast.show({ tone: "info", title: "Cancellation requested", description: "The worker stops at the next safe point." });
      setConfirmCancel(false);
      await detail.reload();
      onChanged();
    } catch (caught) {
      toast.show({ tone: "danger", title: "Could not cancel", description: errorMessage(caught, "Try again in a moment.") });
    }
  };

  return (
    <div className="stack">
      <Card>
        <div className="stack">
          <div className="run-head">
            <Button variant="ghost" size="sm" icon={ArrowLeft} onClick={onBack} className="run-head__back">All runs</Button>
            <div className="run-head__main" style={{ minWidth: 0, flex: 1 }}>
              <h2 className="card__title" style={{ fontSize: "var(--text-xl)" }}><span className="truncate">{execution.name}</span></h2>
              <div className="row muted text-sm" style={{ marginTop: 4 }}>
                <StatusBadge status={execution.status} />
                <span>{humanize(execution.pipeline_type)}</span>
                <span aria-hidden>·</span>
                <span title={formatDateTime(execution.created_at)}>Started {relativeTime(execution.started_at ?? execution.created_at)}</span>
                {duration != null && <><span aria-hidden>·</span><span className="num">{formatDuration(duration)}</span></>}
              </div>
            </div>
            <div className="row">
              {ACTIVE_STATUSES.has(execution.status) && !execution.cancel_requested && <Button icon={Ban} onClick={() => setConfirmCancel(true)}>Cancel</Button>}
              {RETRYABLE_STATUSES.has(execution.status) && <Button variant="primary" icon={RotateCcw} onClick={retry} loading={retrying}>Retry</Button>}
              {execution.source_asset_id && <Button icon={GitBranch} onClick={() => navigate({ page: "lineage", id: execution.source_asset_id! })}>Lineage</Button>}
            </div>
          </div>

          <Progress
            value={progress}
            label={ACTIVE_STATUSES.has(execution.status) ? `Current stage: ${stageLabel(execution.current_stage)}` : execution.status === "completed" ? "All stages finished" : "Stopped"}
            tone={execution.status === "completed" ? "success" : execution.status === "failed" || execution.status === "dead_lettered" ? "danger" : undefined}
          />

          {execution.cancel_requested && ACTIVE_STATUSES.has(execution.status) && <Alert tone="warning">Cancellation requested. The worker stops at the next safe point.</Alert>}
          {execution.error_message && (
            <Alert
              tone="danger"
              title={execution.error_class === "transient" ? "Temporary failure" : execution.error_class === "permanent" ? "Permanent failure" : "Failed"}
              meta={execution.attempts ? `After ${execution.attempts} attempt(s)` : undefined}
            >
              {execution.error_message}
            </Alert>
          )}
        </div>
      </Card>

      <Card flush>
        <div style={{ padding: "0 12px" }}>
          <Tabs
            label="Run details"
            value={tab}
            onChange={setTab}
            items={[
              { value: "stages", label: "Stages", icon: ListTree, count: jobs.length },
              { value: "outputs", label: "Outputs", icon: FileOutput, count: outputs.length },
              { value: "events", label: "Live events", icon: ScrollText, count: runEvents.length },
              { value: "settings", label: "Settings", icon: Settings2 },
            ]}
          />
        </div>
        <div className="card__body">
          {tab === "stages" && <StageList jobs={jobs} />}
          {tab === "outputs" &&
            (outputs.length ? (
              <div className="output-grid">
                {outputs.map((asset) => (
                  <button type="button" key={asset.id} className="asset-card asset-card--sm" onClick={() => navigate({ page: "assets", id: asset.id })}>
                    <AssetPreview asset={asset} token={token} />
                    <span className="asset-card__body">
                      <span className="asset-card__title" title={asset.filename}>{asset.filename}</span>
                      <span className="asset-card__meta num"><span>{humanize(asset.asset_type)}</span><span>{formatBytes(asset.size_bytes)}</span></span>
                    </span>
                  </button>
                ))}
              </div>
            ) : (
              <EmptyState icon={FileOutput} title="No outputs yet">Outputs appear here as each stage stores them.</EmptyState>
            ))}
          {tab === "events" &&
            (runEvents.length ? (
              <ol className="timeline">
                {[...runEvents].reverse().slice(0, 100).map((event) => (
                  <li key={event.id} data-tone={/failed|dead/.test(event.type) ? "danger" : /completed/.test(event.type) ? "success" : /retry/.test(event.type) ? "warning" : "info"}>
                    <span className="timeline__time num">{formatTime(event.occurred_at)}</span>
                    <span>
                      <strong>{humanize(event.type)}</strong>
                      {event.stage && <span className="muted"> · {stageLabel(event.stage)}</span>}
                      {typeof event.progress === "number" && <span className="muted num"> · {Math.round(event.progress)}%</span>}
                      {event.error && <div className="field__error">{String(event.error)}</div>}
                    </span>
                  </li>
                ))}
              </ol>
            ) : (
              <EmptyState icon={ScrollText} title="No live events in this session">Events stream here while the run is active. Earlier history is summarised under Stages.</EmptyState>
            ))}
          {tab === "settings" && (
            <KeyValue
              items={[
                { label: "Run ID", value: <Identifier value={execution.id} /> },
                ...(execution.source_asset_id ? [{ label: "Source asset", value: <Button size="sm" variant="ghost" onClick={() => navigate({ page: "assets", id: execution.source_asset_id! })}>Open source asset</Button> }] : []),
                ...(params.processed_clip_mode ? [{ label: "Processed clip", value: clipModeLabel(params.processed_clip_mode as ProcessedClipMode) }] : []),
                ...(params.frame_extraction_mode ? [{ label: "Frames", value: frameModeLabel(params.frame_extraction_mode as FrameExtractionMode, params.frame_interval_seconds as number | null) }] : []),
                { label: "Queue", value: execution.queue ?? "default", info: "Large files run on a separate queue so they never hold up small ones." },
                { label: "Attempts", value: <span className="num">{formatNumber(execution.attempts ?? 1)}</span> },
                { label: "Created", value: formatDateTime(execution.created_at) },
                { label: "Finished", value: formatDateTime(execution.completed_at) },
              ]}
            />
          )}
        </div>
      </Card>

      <ConfirmDialog
        open={confirmCancel}
        onCancel={() => setConfirmCancel(false)}
        onConfirm={cancel}
        options={{
          title: "Cancel this run?",
          description: "Outputs already stored are kept. You can retry the run later.",
          confirmLabel: "Cancel run",
          tone: "danger",
        }}
      />
    </div>
  );
}

function StageList({ jobs }: { jobs: ProcessingJob[] }) {
  const byStage = new Map(jobs.map((job) => [job.stage, job]));
  const known = STAGES.filter((stage) => byStage.has(stage.id));
  const extra = jobs.filter((job) => !STAGES.some((stage) => stage.id === job.stage));
  if (!jobs.length) return <EmptyState icon={Clock3} title="Waiting for a worker">Stages appear when a worker picks up the run.</EmptyState>;
  return (
    <ol className="stage-list">
      {[...known.map((stage) => ({ stage, job: byStage.get(stage.id)! })), ...extra.map((job) => ({ stage: { id: job.stage, label: humanize(job.stage), description: "" }, job }))].map(({ stage, job }, index) => {
        const seconds = Number(job.metrics.duration_seconds ?? NaN);
        return (
          <li key={job.id} className="stage" data-status={job.status}>
            <span className="stage__index num" aria-hidden>{index + 1}</span>
            <span className="stage__body">
              <span className="row row--between">
                <span className="row" style={{ gap: 6 }}>
                  <strong>{stage.label}</strong>
                  {stage.description && <InfoTip>{stage.description}</InfoTip>}
                </span>
                <StatusBadge status={job.status} />
              </span>
              {job.status === "running" && <Progress value={job.progress} size="sm" />}
              <span className="muted text-sm num">
                {Number.isFinite(seconds) ? formatDuration(seconds) : job.status === "running" ? "In progress" : ""}
                {job.retry_count > 0 && ` · ${job.retry_count} retr${job.retry_count === 1 ? "y" : "ies"}`}
                {job.worker_name && ` · worker ${job.worker_name}`}
              </span>
              {job.error_message && <span className="field__error">{job.error_message}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
