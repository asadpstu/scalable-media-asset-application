/**
 * Top-bar activity centre: every upload and processing run in flight, with
 * live progress, visible from any page. The badge counts work in progress.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Bell, CheckCheck, Pause, Play, X } from "lucide-react";
import type { PipelineExecution } from "@/entities";
import { pipelinesApi } from "@/entities/pipeline/api";
import { usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { isActive, useUploads, type UploadJob } from "@/features/uploads/UploadManager";
import { formatBytes, formatDuration, formatRate, relativeTime } from "@/shared/lib/format";
import { EmptyState, IconButton, Progress, StatusBadge, statusTone } from "@/shared/ui";

const RUNNING = new Set(["queued", "running", "retrying"]);

function UploadRow({ job }: { job: UploadJob }) {
  const { pause, resume, cancel, dismiss } = useUploads();
  const active = isActive(job);
  return (
    <div className="activity__item">
      <div className="activity__head">
        <span className="activity__name" title={job.file.name}>{job.file.name}</span>
        <StatusBadge status={job.phase} />
      </div>
      {(active || job.phase === "paused") && <Progress value={job.percent} size="sm" tone={job.phase === "paused" ? "warning" : undefined} />}
      <div className="activity__meta">
        <span>
          {formatBytes(job.uploadedBytes)} of {formatBytes(job.file.size)}
          {job.phase === "uploading" && job.bytesPerSecond > 0 && ` · ${formatRate(job.bytesPerSecond)}`}
        </span>
        <span>
          {job.phase === "uploading" && job.etaSeconds != null ? `${formatDuration(job.etaSeconds)} left` : job.error ? "" : `${Math.round(job.percent)}%`}
        </span>
      </div>
      {job.error && <div className="field__error">{job.error}</div>}
      <div className="row" style={{ justifyContent: "flex-end", gap: 2 }}>
        {job.phase === "uploading" && <IconButton icon={Pause} label="Pause upload" size="sm" onClick={() => void pause(job.key)} />}
        {(job.phase === "paused" || job.phase === "failed") && job.uploadId && <IconButton icon={Play} label="Resume upload" size="sm" onClick={() => void resume(job.key)} />}
        {(active || job.phase === "paused" || job.phase === "failed") && <IconButton icon={X} label="Cancel upload" size="sm" onClick={() => void cancel(job.key)} />}
        {!active && job.phase !== "paused" && <IconButton icon={CheckCheck} label="Clear from list" size="sm" onClick={() => dismiss(job.key)} />}
      </div>
    </div>
  );
}

export function ActivityCenter({ token, onOpenPipeline }: { token: string; onOpenPipeline: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const [runs, setRuns] = useState<PipelineExecution[]>([]);
  const { jobs } = useUploads();
  const { events } = usePipelineEvents();
  const rootRef = useRef<HTMLDivElement>(null);

  // Refresh the run list on open and whenever a terminal/started event arrives.
  const lastEventId = events.length ? events[events.length - 1].id : 0;
  useEffect(() => {
    let cancelled = false;
    pipelinesApi
      .list(token, 15)
      .then((items) => !cancelled && setRuns(items))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [token, open, lastEventId]);

  // Live progress between list refreshes, from the event stream.
  const progress = useMemo(() => {
    const map = new Map<string, number>();
    for (const event of events) if (typeof event.execution_progress === "number") map.set(event.execution_id, event.execution_progress);
    return map;
  }, [events]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => !rootRef.current?.contains(event.target as Node) && setOpen(false);
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const activeUploads = jobs.filter((job) => isActive(job) || job.phase === "paused");
  const activeRuns = runs.filter((run) => RUNNING.has(run.status));
  const busy = activeUploads.length + activeRuns.length;
  const recentRuns = runs.filter((run) => !RUNNING.has(run.status)).slice(0, 5);
  const finishedUploads = jobs.filter((job) => !isActive(job) && job.phase !== "paused");

  return (
    <div ref={rootRef} style={{ position: "relative" }}>
      <IconButton
        icon={Bell}
        label={busy ? `Activity: ${busy} in progress` : "Activity"}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((value) => !value)}
        badge={busy ? <span className="notify-badge" aria-hidden>{busy > 9 ? "9+" : busy}</span> : undefined}
      />
      {open && (
        <div className="popover" role="dialog" aria-label="Activity">
          <div className="popover__header">
            <span>Activity</span>
            <span className="muted text-sm num">{busy ? `${busy} in progress` : "Nothing running"}</span>
          </div>
          <div className="activity">
            {!jobs.length && !runs.length && <EmptyState icon={Bell} title="No activity yet">Uploads and processing runs appear here while they run.</EmptyState>}
            {activeUploads.length > 0 && <div className="activity__group">Uploading</div>}
            {activeUploads.map((job) => <UploadRow key={job.key} job={job} />)}
            {activeRuns.length > 0 && <div className="activity__group">Processing</div>}
            {activeRuns.map((run) => (
              <button
                type="button"
                key={run.id}
                className="activity__item"
                style={{ width: "100%", textAlign: "left", background: "none", border: 0, borderBottom: "1px solid var(--border)" }}
                onClick={() => {
                  setOpen(false);
                  onOpenPipeline(run.id);
                }}
              >
                <div className="activity__head">
                  <span className="activity__name">{run.name}</span>
                  <StatusBadge status={run.status} />
                </div>
                <Progress value={progress.get(run.id) ?? run.progress} size="sm" />
                <div className="activity__meta">
                  <span>{run.current_stage ? `Stage: ${run.current_stage.replaceAll("_", " ")}` : "Waiting for a worker"}</span>
                  <span>{Math.round(progress.get(run.id) ?? run.progress)}%</span>
                </div>
              </button>
            ))}
            {(finishedUploads.length > 0 || recentRuns.length > 0) && <div className="activity__group">Recently finished</div>}
            {finishedUploads.map((job) => <UploadRow key={job.key} job={job} />)}
            {recentRuns.map((run) => (
              <button
                type="button"
                key={run.id}
                className="activity__item"
                style={{ width: "100%", textAlign: "left", background: "none", border: 0, borderBottom: "1px solid var(--border)" }}
                onClick={() => {
                  setOpen(false);
                  onOpenPipeline(run.id);
                }}
              >
                <div className="activity__head">
                  <span className="activity__name">{run.name}</span>
                  <StatusBadge status={run.status} />
                </div>
                <div className="activity__meta">
                  <span data-tone={statusTone(run.status)}>{run.error_message ?? "Processing run"}</span>
                  <span>{relativeTime(run.completed_at ?? run.created_at)}</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
